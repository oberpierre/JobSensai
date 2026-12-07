import json
import unittest
from unittest.mock import MagicMock, patch

from llm import adapter_files
from llm.adapter_files import _adapter_names, _mapping_names, staged_paths
from llm.worker import LLMWorker
from publisher.publisher import FollowOn

_DOMAIN = "boards-api.acme.com"
_URL = "https://boards-api.acme.com/v1/boards/acme/jobs"
_POSTING = {"id": 1, "title": "Engineer"}
_RECORD = {
    "raw_content": json.dumps(_POSTING),
    "content_type": "application/json",
    "source_url": _URL,
}
_INDEX = _mapping_names(_DOMAIN, "index")
_DETAIL = _mapping_names(_DOMAIN, "detail")
_TASK = {
    "artifact": "mapping",
    "domain": _DOMAIN,
    "url": _URL,
    "body": json.dumps({"jobs": [_POSTING]}),
}


def _worker(rechainable: bool) -> tuple[LLMWorker, MagicMock]:
    redis = MagicMock()
    redis.set.return_value = True
    publisher = MagicMock()
    publisher.has_existing_pr.return_value = True
    publisher.is_rechainable.return_value = rechainable
    publisher.worked = []
    publisher.rechain.side_effect = lambda board, kind, domain, work: (
        publisher.worked.append(work()) or True
    )
    with patch("redis.Redis", return_value=redis):
        worker = LLMWorker(publisher=publisher)
    worker._run_adapter_tests = MagicMock(return_value=(True, "PASSED"))
    worker._sample_postings = MagicMock(return_value=[_RECORD])
    return worker, publisher


def _process(worker: LLMWorker) -> MagicMock:
    with (
        patch("llm.learning_task.LLMModel"),
        patch("llm.learning_task.learn_mapping", return_value=(_DETAIL, "m")) as learn,
        patch("llm.learning_task.company_note", return_value=""),
    ):
        worker.process_task(json.dumps(_TASK).encode(), "discovery_learning_tasks")
    return learn


class TestRechain(unittest.TestCase):
    def test_open_board_pr_without_detail_is_rechained(self):
        worker, publisher = _worker(rechainable=True)

        learn = _process(worker)

        detail_path = staged_paths(_DETAIL.basename, "mapping")[0]
        publisher.is_rechainable.assert_called_once_with(
            "boards_api_acme_com_v1", "mapping", detail_path
        )
        (call,) = publisher.rechain.call_args_list
        self.assertEqual(call.args[:3], ("boards_api_acme_com_v1", "mapping", _DOMAIN))
        worker._sample_postings.assert_called_once_with(
            _URL, adapter_files._mapping_path(_INDEX)
        )
        self.assertEqual(learn.call_args.args[1:4], (_DOMAIN, _URL, _POSTING))
        self.assertEqual(learn.call_args.args[4], "detail")
        self.assertEqual(
            [c.args[0] for c in worker._run_adapter_tests.call_args_list],
            [
                staged_paths(_INDEX.basename, "mapping"),
                staged_paths(_DETAIL.basename, "mapping"),
            ],
        )
        ((index_passed, step),) = publisher.worked
        self.assertTrue(index_passed)
        self.assertIsInstance(step, FollowOn)
        self.assertEqual(step.paths, staged_paths(_DETAIL.basename, "mapping"))
        publisher.publish.assert_not_called()

    def test_a_board_pr_that_is_not_rechainable_learns_nothing(self):
        worker, publisher = _worker(rechainable=False)

        learn = _process(worker)

        publisher.rechain.assert_not_called()
        learn.assert_not_called()
        worker._sample_postings.assert_not_called()
        publisher.publish.assert_not_called()


class TestHtmlRechain(unittest.TestCase):
    def test_open_board_pr_without_detail_is_rechained(self):
        domain = "jobs.acme.com"
        url = "https://jobs.acme.com/listing"
        discovery = _adapter_names(domain, "discovery")
        extraction = _adapter_names(domain, "extraction")
        record = {
            "raw_content": "<html><h1>Engineer</h1></html>",
            "content_type": "text/html",
            "source_url": "https://jobs.acme.com/job/1",
        }
        worker, publisher = _worker(rechainable=True)
        worker._sample_postings = MagicMock(return_value=[record])
        worker._learn_extraction = MagicMock(return_value=(extraction, "m"))
        worker._learn_discovery = MagicMock()
        task = {"domain": domain, "url": url, "html": "<html><a href='/j'>x</a></html>"}

        worker.process_task(json.dumps(task).encode(), "discovery_learning_tasks")

        publisher.is_rechainable.assert_called_once_with(
            "jobs_acme_com_v1",
            "adapter",
            staged_paths(extraction.basename, "adapter")[0],
        )
        worker._learn_discovery.assert_not_called()
        worker._sample_postings.assert_called_once_with(
            url, adapter_files._adapter_path(discovery)
        )
        worker._learn_extraction.assert_called_once_with(
            domain, record["source_url"], record["raw_content"]
        )
        ((index_passed, step),) = publisher.worked
        self.assertTrue(index_passed)
        self.assertEqual(step.adapter_type, "extraction")
        self.assertEqual(step.paths, staged_paths(extraction.basename, "adapter"))
        self.assertEqual(
            worker._run_adapter_tests.call_args_list[0].args[0],
            staged_paths(discovery.basename, "adapter"),
        )
        publisher.publish.assert_not_called()


if __name__ == "__main__":
    unittest.main()
