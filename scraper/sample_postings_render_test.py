import unittest
from unittest.mock import MagicMock

from scrapy.http import HtmlResponse

from adapters.adapters.base import DiscoveryAdapter, IndexMapping, PostingRef
from scraper.sample_postings import SamplingSpider


class _Board(DiscoveryAdapter):
    domains = ["board.example.com"]

    def get_job_links(self, html, url):
        return ["https://board.example.com/job/1", "https://board.example.com/job/2"]

    def get_next_page_links(self, html, url):
        return []


class _Api(IndexMapping):
    domains = ["api.example.com"]

    def references(self, document, start_url):
        return [PostingRef(url="https://api.example.com/jobs/1", document=None)]


def _listing(url, body, request):
    return HtmlResponse(url, body=body, encoding="utf-8", request=request)


class TestSamplePostingsRender(unittest.TestCase):
    LISTING = "<html><body><a href='/job/1'>One</a></body></html>"
    SHELL = "<html><body><div id='root'></div></body></html>"
    URL = "https://board.example.com/jobs"

    def _spider(self, render):
        spider = SamplingSpider(self.URL, _Board(), render=render)
        spider.registry.get_extraction_adapter = MagicMock(return_value=None)
        return spider

    def _requests_after_listing(self, spider):
        (first,) = list(spider.start_requests())
        response = _listing(self.URL, self.LISTING, first)
        return first, list(spider.parse(response))

    def test_sample_postings_renders_when_asked(self):
        rendered = self._spider(render=True)
        first, queued = self._requests_after_listing(rendered)
        self.assertTrue(first.meta["playwright"])
        self.assertEqual(len(queued), 1)
        self.assertTrue(queued[0].meta["playwright"])
        queued += list(rendered.parse_job(_listing(self.URL, "x", first)))
        self.assertTrue(all(r.meta["playwright"] for r in queued))

        plain = self._spider(render=False)
        first, queued = self._requests_after_listing(plain)
        self.assertFalse(first.meta.get("playwright"))
        self.assertFalse(queued[0].meta.get("playwright"))

    def test_an_api_boards_postings_are_rendered_but_its_listing_is_not(self):
        url = "https://api.example.com/jobs"
        for render in (True, False):
            spider = SamplingSpider(url, _Api(), render=render)
            (first,) = list(spider.start_requests())
            self.assertFalse(first.meta.get("playwright"))
            response = HtmlResponse(url, body=b"[]", encoding="utf-8", request=first)
            (posting,) = list(spider.parse_api(response))
            self.assertEqual(bool(posting.meta.get("playwright")), render)

    def test_a_shell_listings_rendered_retry_is_followed(self):
        spider = self._spider(render=False)
        (first,) = list(spider.start_requests())
        (retry,) = list(spider.parse(_listing(self.URL, self.SHELL, first)))
        self.assertEqual(retry.url, self.URL)
        self.assertTrue(retry.meta["playwright"])
        self.assertTrue(retry.dont_filter)
        self.assertEqual(retry.callback, spider.parse)

    def test_a_single_page_is_requested_rendered_without_an_artifact(self):
        spider = SamplingSpider(self.URL, None, render=True, single_page=True)
        (request,) = list(spider.start_requests())
        self.assertEqual(request.url, self.URL)
        self.assertTrue(request.meta["playwright"])
        list(spider.parse_job(_listing(self.URL, self.LISTING, request)))
        self.assertEqual(
            spider.records,
            [
                {
                    "raw_content": self.LISTING,
                    "content_type": "text/html",
                    "source_url": self.URL,
                }
            ],
        )


if __name__ == "__main__":
    unittest.main()
