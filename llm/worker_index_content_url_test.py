import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from llm.worker import LLMWorker

_NO_PAGING_NOTE = "Paging evidence: none: first page only."
_DOMAIN = "careers.acme.com"
_URL = "https://careers.acme.com/api/search?start=0"
_JOB = "https://careers.acme.com/careers/job/1"
_RESPONSE = {
    "data": {
        "positions": [
            {
                "id": 1,
                "positionUrl": "/careers/job/1",
                "detailsPath": "/api/v1/job/1/details?lang=en",
            }
        ]
    }
}
_JMESPATH = {"postings": "data.positions[]", "posting_url": "positionUrl"}


class _RecordingPublisher:
    def __init__(self) -> None:
        self.published: list[dict] = []

    def has_existing_pr(self, basename: str, kind: str, also=(), board=None) -> bool:
        return False

    def can_publish(self) -> bool:
        return True

    def publish(self, **kwargs) -> str:
        self.published.append(kwargs)
        return "https://github.com/acme/repo/pull/9"


class TestIndexMappingNamesItsInferredContentUrls(unittest.TestCase):
    def _learn(self, truth: dict) -> dict:
        model = MagicMock()
        model.model_name = "acme-test-model"
        model.generate_mapping_expected.return_value = json.dumps(truth)
        model.generate_mapping.return_value = json.dumps({"jmespath": _JMESPATH})
        publisher = _RecordingPublisher()
        redis = MagicMock()
        redis.set.return_value = True
        with patch("redis.Redis", return_value=redis):
            worker = LLMWorker(
                redis_host="localhost", redis_port=6379, publisher=publisher
            )
        worker._run_adapter_tests = MagicMock(return_value=(True, "PASSED"))
        task = {
            "artifact": "mapping",
            "domain": _DOMAIN,
            "url": _URL,
            "body": json.dumps(_RESPONSE),
        }
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("llm.adapter_files._ADAPTERS_DIR", Path(tmp)),
            patch("llm.learning_task.LLMModel", return_value=model),
        ):
            worker.process_task(
                json.dumps(task).encode("utf-8"), "discovery_learning_tasks"
            )
        self.assertEqual(len(publisher.published), 1)
        return publisher.published[0]

    def test_an_inferred_content_url_is_named_in_the_pr_body(self):
        inferred = "https://careers.acme.com/api/v1/job-details/1"
        published = self._learn({"job_links": [_JOB], "content_urls": {_JOB: inferred}})
        self.assertIn(inferred, published["notes"])

    def test_a_content_url_whose_path_is_in_the_response_adds_no_note(self):
        read = "https://careers.acme.com/api/v1/job/1/details"
        published = self._learn({"job_links": [_JOB], "content_urls": {_JOB: read}})
        self.assertEqual(published["notes"], _NO_PAGING_NOTE)

    def test_a_content_url_whose_path_and_query_are_in_the_response_adds_no_note(self):
        read = "https://careers.acme.com/api/v1/job/1/details?lang=en"
        self.assertIn("/api/v1/job/1/details?lang=en", json.dumps(_RESPONSE))
        published = self._learn({"job_links": [_JOB], "content_urls": {_JOB: read}})
        self.assertEqual(published["notes"], _NO_PAGING_NOTE)

    def test_a_content_url_whose_query_is_not_in_the_response_is_named(self):
        built = "https://careers.acme.com/api/v1/job/1/details?lang=fr"
        published = self._learn({"job_links": [_JOB], "content_urls": {_JOB: built}})
        self.assertIn(built, published["notes"])

    def test_an_index_mapping_without_content_urls_adds_no_note(self):
        published = self._learn({"job_links": [_JOB]})
        self.assertEqual(published["notes"], _NO_PAGING_NOTE)


if __name__ == "__main__":
    unittest.main()
