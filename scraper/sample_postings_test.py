import json
import os
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

_FEED = {
    "jobs": [
        {"id": i, "title": f"Engineer {i}", "absolute_url": f"https://acme.test/{i}"}
        for i in range(1, 6)
    ]
}
_INDEX_MAPPING = {
    "jmespath": {"postings": "jobs[]", "posting_url": "absolute_url"},
    "version": 1,
    "type": "index",
    "domains": ["127.0.0.1"],
}


class _Feed(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/feed"):
            body = json.dumps(_FEED).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
        else:
            body = b"not found"
            self.send_response(404)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class TestSamplePostings(unittest.TestCase):
    def test_sample_postings_prints_element_records(self):
        server = HTTPServer(("127.0.0.1", 0), _Feed)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        start_url = f"http://127.0.0.1:{server.server_port}/feed"
        with tempfile.TemporaryDirectory() as tmp:
            index = Path(tmp) / "index.json"
            index.write_text(json.dumps(_INDEX_MAPPING))
            result = subprocess.run(
                [os.environ["SAMPLE_POSTINGS"], start_url, str(index)],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        records = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual(
            records,
            [
                {
                    "raw_content": json.dumps(job, ensure_ascii=False),
                    "content_type": "application/json",
                    "source_url": start_url,
                }
                for job in _FEED["jobs"][:3]
            ],
        )


class _ContentHost(BaseHTTPRequestHandler):
    """Answers a posting's first request 429 with a cookie, then 200 once it returns."""

    seen: list[tuple[str, str]] = []

    def do_GET(self):
        type(self).seen.append((self.path, self.headers.get("User-Agent", "")))
        port = self.server.server_port
        if self.path == "/robots.txt":
            body = b"User-agent: *\nDisallow: /private/\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
        elif self.path == "/feed":
            jobs = [
                {
                    "id": i,
                    "url": f"https://acme.test/{i}",
                    "detail": f"http://127.0.0.1:{port}/{d}/{i}",
                }
                for i, d in ((1, "public"), (2, "private"), (3, "public"))
            ]
            body = json.dumps({"jobs": jobs}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
        elif "session=ok" not in (self.headers.get("Cookie") or ""):
            body = b"slow down"
            self.send_response(429)
            self.send_header("Set-Cookie", "session=ok; Path=/")
        else:
            body = f"<html>posting {self.path}</html>".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class TestSamplePostingsContentUrl(unittest.TestCase):
    def test_sample_postings_follows_content_url(self):
        _ContentHost.seen = []
        server = HTTPServer(("127.0.0.1", 0), _ContentHost)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        port = server.server_port
        mapping = {
            "jmespath": {
                "postings": "jobs[]",
                "posting_url": "url",
                "content_url": "detail",
            },
            "version": 1,
            "type": "index",
            "domains": ["127.0.0.1"],
        }
        with tempfile.TemporaryDirectory() as tmp:
            index = Path(tmp) / "index.json"
            index.write_text(json.dumps(mapping))
            result = subprocess.run(
                [
                    os.environ["SAMPLE_POSTINGS"],
                    f"http://127.0.0.1:{port}/feed",
                    str(index),
                ],
                capture_output=True,
                text=True,
                timeout=90,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        records = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual(
            sorted(r["source_url"] for r in records),
            [f"http://127.0.0.1:{port}/public/{i}" for i in (1, 3)],
        )
        self.assertEqual(
            {r["raw_content"] for r in records},
            {f"<html>posting /public/{i}</html>" for i in (1, 3)},
        )
        self.assertEqual({r["content_type"] for r in records}, {"text/html"})
        paths = [p for p, _ in _ContentHost.seen]
        self.assertNotIn("/private/2", paths)
        self.assertIn("/robots.txt", paths)
        agents = {ua for p, ua in _ContentHost.seen if p.startswith("/public/")}
        self.assertEqual(len(agents), 1)
        self.assertTrue(next(iter(agents)).startswith("JobSensaiBot/1.0"))


_ADAPTER = """
from adapters.adapters.base import DiscoveryAdapter


class AcmeDiscoveryAdapter(DiscoveryAdapter):
    domains = ["127.0.0.1"]

    def get_job_links(self, html, url):
        return [url.rsplit("/", 1)[0] + f"/job/{i}" for i in (1, 2, 3, 4)]

    def get_next_page_links(self, html, url):
        return [url.rsplit("/", 1)[0] + "/listing?page=2"]
"""


class _HtmlBoard(BaseHTTPRequestHandler):
    seen: list[str] = []

    def do_GET(self):
        type(self).seen.append(self.path)
        if self.path == "/robots.txt":
            self.send_response(404)
            body = b""
        else:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            body = f"<html>page {self.path}</html>".encode()
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class TestSamplePostingsHtml(unittest.TestCase):
    def test_sample_postings_fetches_html_detail_pages(self):
        _HtmlBoard.seen = []
        server = HTTPServer(("127.0.0.1", 0), _HtmlBoard)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        port = server.server_port
        with tempfile.TemporaryDirectory() as tmp:
            adapter = Path(tmp) / "acme_discovery_v1.py"
            adapter.write_text(_ADAPTER)
            result = subprocess.run(
                [
                    os.environ["SAMPLE_POSTINGS"],
                    f"http://127.0.0.1:{port}/listing",
                    str(adapter),
                ],
                capture_output=True,
                text=True,
                timeout=90,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        records = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual(
            [r["source_url"] for r in records],
            [f"http://127.0.0.1:{port}/job/{i}" for i in (1, 2, 3)],
        )
        self.assertEqual(
            [r["raw_content"] for r in records],
            [f"<html>page /job/{i}</html>" for i in (1, 2, 3)],
        )
        self.assertEqual({r["content_type"] for r in records}, {"text/html"})
        self.assertNotIn("/listing?page=2", _HtmlBoard.seen)
        self.assertNotIn("/job/4", _HtmlBoard.seen)


if __name__ == "__main__":
    unittest.main()
