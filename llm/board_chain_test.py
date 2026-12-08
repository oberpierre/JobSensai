import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from llm import board_chain


class TestSamplePostings(unittest.TestCase):
    def _stub(self, script: str):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "sample_postings"
        path.write_text(f"#!/bin/sh\n{script}\n")
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
        env = patch.dict(os.environ, {"SAMPLE_POSTINGS_BIN": str(path)})
        env.start()
        self.addCleanup(env.stop)

    def test_the_last_stdout_line_is_the_records_and_the_arguments_reach_the_run(self):
        self._stub(
            'echo noise\nprintf \'[{"start": "%s", "index": "%s"}]\\n\' "$1" "$2"'
        )
        url = "https://a.test/feed"
        records = board_chain.sample_postings(url, Path("/x/i.json"))
        self.assertEqual(records, [{"start": url, "index": "/x/i.json"}])

    def test_a_failed_run_raises_rather_than_returning_no_records(self):
        self._stub("echo '[]'\nexit 3")
        with self.assertRaises(subprocess.CalledProcessError):
            board_chain.sample_postings("https://a.test/feed", Path("/x/i.json"))

    def test_output_that_is_not_a_json_list_raises(self):
        for script in ("echo not-json", "echo '{\"a\": 1}'", "true"):
            with self.subTest(script=script):
                self._stub(script)
                with self.assertRaises(ValueError):
                    board_chain.sample_postings(
                        "https://a.test/feed", Path("/x/i.json")
                    )

    def test_a_run_past_the_timeout_raises(self):
        self._stub("sleep 5")
        with (
            patch.object(board_chain, "SAMPLE_TIMEOUT_SECONDS", 0.5),
            self.assertRaises(subprocess.TimeoutExpired),
        ):
            board_chain.sample_postings("https://a.test/feed", Path("/x/i.json"))

    def test_fetch_page_passes_the_page_flag_and_returns_the_body(self):
        self._stub('printf \'[{"raw_content": "<p>%s %s</p>"}]\\n\' "$1" "$2"')
        body = board_chain.fetch_page("https://a.test/job/1")
        self.assertEqual(body, "<p>--page https://a.test/job/1</p>")

    def test_fetch_page_with_no_record_raises(self):
        self._stub("echo '[]'")
        with self.assertRaises(ValueError):
            board_chain.fetch_page("https://a.test/job/1")


if __name__ == "__main__":
    unittest.main()
