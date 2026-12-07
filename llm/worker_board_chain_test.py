import json
import unittest
from unittest.mock import MagicMock, patch

from llm import adapter_files
from llm.adapter_files import _mapping_names, staged_paths
from llm.model import extraction_num_ctx, index_num_ctx
from llm.worker import LLMWorker

_DOMAIN = "boards-api.acme.com"
_URL = "https://boards-api.acme.com/v1/boards/acme/jobs"
_POSTING = {"id": 1, "title": "Engineer", "absolute_url": "https://acme.com/jobs/1"}
_RECORD = {
    "raw_content": json.dumps(_POSTING),
    "content_type": "application/json",
    "source_url": _URL,
}
_INDEX = _mapping_names(_DOMAIN, "index")
_DETAIL = _mapping_names(_DOMAIN, "detail")


class TestBoardChain(unittest.TestCase):
    def test_complete_api_board_publishes_index_and_detail_on_one_branch(self):
        redis = MagicMock()
        redis.set.return_value = True
        publisher = MagicMock()
        publisher.has_existing_pr.return_value = False
        publisher.publish.return_value = "https://github.com/acme/repo/pull/9"
        with patch("redis.Redis", return_value=redis):
            worker = LLMWorker(publisher=publisher)
        worker._run_adapter_tests = MagicMock(return_value=(True, "PASSED"))
        worker._sample_postings = MagicMock(return_value=[_RECORD])
        task = {
            "artifact": "mapping",
            "domain": _DOMAIN,
            "url": _URL,
            "body": json.dumps({"jobs": [_POSTING]}),
        }

        def learned(model, domain, url, document, mapping_type):
            names = _INDEX if mapping_type == "index" else _DETAIL
            return names, "m"

        with (
            patch("llm.learning_task.LLMModel") as model_cls,
            patch("llm.learning_task.learn_mapping", side_effect=learned) as learn,
            patch("llm.learning_task.company_note", return_value="CO"),
            patch("llm.learning_task.content_url_note", return_value=""),
        ):
            requeued = worker.process_task(
                json.dumps(task).encode(), "discovery_learning_tasks"
            )

        self.assertFalse(requeued)
        worker._sample_postings.assert_called_once_with(
            _URL, adapter_files._mapping_path(_INDEX)
        )
        self.assertEqual(
            [call.args[4] for call in learn.call_args_list], ["index", "detail"]
        )
        detail_call = learn.call_args_list[1]
        self.assertEqual(detail_call.args[1:4], (_DOMAIN, _URL, _POSTING))
        self.assertEqual(
            [call.kwargs["num_ctx"] for call in model_cls.call_args_list],
            [index_num_ctx(), extraction_num_ctx()],
        )
        publisher.publish.assert_called_once()
        kwargs = publisher.publish.call_args.kwargs
        self.assertEqual(kwargs["basename"], "boards_api_acme_com_v1")
        self.assertEqual(kwargs["kind"], "mapping")
        self.assertEqual(kwargs["paths"], staged_paths(_INDEX.basename, "mapping"))
        (follow_on,) = kwargs["then"]
        self.assertEqual(follow_on.adapter_type, "detail")
        self.assertEqual(follow_on.paths, staged_paths(_DETAIL.basename, "mapping"))
        self.assertEqual(follow_on.notes, "CO")
        self.assertEqual(
            [call.args[0] for call in worker._run_adapter_tests.call_args_list],
            [kwargs["paths"], follow_on.paths],
        )
        redis.set.assert_called_once()
        self.assertEqual(
            redis.set.call_args.args[0], f"LEARNING_IN_PROGRESS:index:{_DOMAIN}"
        )


if __name__ == "__main__":
    unittest.main()
