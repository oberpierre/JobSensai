import unittest
from unittest.mock import MagicMock, patch

from llm import adapter_files
from llm.adapter_files import _adapter_names, staged_paths
from llm.learning_errors import UnlearnablePage
from llm.worker import LLMWorker

_DOMAIN = "jobs.acme.com"
_URL = "https://jobs.acme.com/listing"
_INDEX_HTML = "<html><a href='/job/1'>Engineer</a></html>"
_DISCOVERY = _adapter_names(_DOMAIN, "discovery")
_EXTRACTION = _adapter_names(_DOMAIN, "extraction")
_RECORD = {
    "raw_content": "<html><h1>Engineer</h1></html>",
    "content_type": "text/html",
    "source_url": "https://jobs.acme.com/job/1",
}


def _worker(passed: bool = True) -> LLMWorker:
    redis = MagicMock()
    redis.set.return_value = True
    publisher = MagicMock()
    publisher.has_existing_pr.return_value = False
    publisher.publish.return_value = "https://github.com/acme/repo/pull/9"
    with patch("redis.Redis", return_value=redis):
        worker = LLMWorker(publisher=publisher)
    worker._run_adapter_tests = MagicMock(return_value=(passed, "PASSED"))
    worker._learn_discovery = MagicMock(return_value=(_DISCOVERY, "m"))
    worker._learn_extraction = MagicMock(return_value=(_EXTRACTION, "m"))
    worker._sample_postings = MagicMock(return_value=[_RECORD])
    return worker


def _run(worker: LLMWorker) -> bool:
    import json

    task = {"domain": _DOMAIN, "url": _URL, "html": _INDEX_HTML}
    return worker.process_task(json.dumps(task).encode(), "discovery_learning_tasks")


class TestHtmlBoardChain(unittest.TestCase):
    def test_html_board_publishes_discovery_and_extraction_on_one_branch(self):
        worker = _worker()
        self.assertFalse(_run(worker))

        worker._sample_postings.assert_called_once_with(
            _URL, adapter_files._adapter_path(_DISCOVERY), render=False
        )
        worker._learn_extraction.assert_called_once_with(
            _DOMAIN, _RECORD["source_url"], _RECORD["raw_content"], rendered=False
        )
        worker._learn_discovery.assert_called_once()
        kwargs = worker.publisher.publish.call_args.kwargs
        self.assertEqual(kwargs["basename"], "jobs_acme_com_v1")
        self.assertEqual(kwargs["kind"], "adapter")
        self.assertEqual(kwargs["paths"], staged_paths(_DISCOVERY.basename, "adapter"))
        (follow_on,) = kwargs["then"]
        self.assertEqual(follow_on.adapter_type, "extraction")
        self.assertEqual(follow_on.kind, "adapter")
        self.assertEqual(follow_on.paths, staged_paths(_EXTRACTION.basename, "adapter"))
        self.assertNotIn("unchained", kwargs)
        worker.redis_client.set.assert_called_once()

    def test_red_index_gate_still_chains_the_extraction(self):
        worker = _worker(False)
        worker._run_adapter_tests.side_effect = [(False, "FAILED"), (True, "PASSED")]
        _run(worker)

        kwargs = worker.publisher.publish.call_args.kwargs
        self.assertFalse(kwargs["passed"])
        (follow_on,) = kwargs["then"]
        self.assertEqual(follow_on.adapter_type, "extraction")
        self.assertNotIn("unchained", kwargs)

    def test_unchainable_html_board_publishes_discovery_alone_as_draft(self):
        elsewhere = {**_RECORD, "source_url": "https://other.example.com/job/1"}
        cases = {
            "empty": ([{**_RECORD, "raw_content": " "}], None),
            "the index response itself": (
                [{**_RECORD, "raw_content": _INDEX_HTML}],
                None,
            ),
            "other.example.com": ([elsewhere], None),
            "grounded no title": (
                [_RECORD] * 3,
                UnlearnablePage("truth agent grounded no title or description"),
            ),
            "no records": ([], None),
        }
        for why, (records, error) in cases.items():
            with self.subTest(why):
                worker = _worker()
                worker._sample_postings.return_value = records
                worker._learn_extraction.side_effect = error
                _run(worker)
                kwargs = worker.publisher.publish.call_args.kwargs
                self.assertEqual(kwargs["then"], [])
                self.assertIn(why, kwargs["unchained"])
                self.assertEqual(worker._learn_extraction.call_count, 6 if error else 0)


if __name__ == "__main__":
    unittest.main()
