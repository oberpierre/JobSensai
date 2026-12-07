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


if __name__ == "__main__":
    unittest.main()
