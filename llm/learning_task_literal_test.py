import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from llm.adapter_files import _mapping_names, staged_paths
from llm.worker import LLMWorker

_DOMAIN = "api.ashbyhq.com"
_KEY = "api.ashbyhq.com/posting-api/job-board/mistral"
_URL = f"https://{_KEY}?includeCompensation=true"
_HOST = _mapping_names(_DOMAIN, "detail")
_OVERLAY = _mapping_names(_KEY, "overlay")
_POSTING = {"title": "Engineer", "descriptionPlain": "Build things"}
_TRUTH = {
    "title": "Engineer",
    "company_name": "Mistral AI",
    "description_source": {"field": "descriptionPlain", "html_escaped": False},
}
_EXPRESSIONS = {
    "title": "title",
    "company_name": "'Mistral AI'",
    "description": "descriptionPlain",
}


def _worker() -> tuple[LLMWorker, MagicMock]:
    redis = MagicMock()
    redis.set.return_value = True
    publisher = MagicMock()
    publisher.has_existing_pr.return_value = False
    publisher.publish.return_value = "https://example/pr/1"
    with patch("redis.Redis", return_value=redis):
        worker = LLMWorker(publisher=publisher)
    worker._run_adapter_tests = MagicMock(return_value=(True, "ok"))
    return worker, publisher


def _model(expressions: dict) -> MagicMock:
    model = MagicMock()
    model.model_name = "fake-model"
    model.generate_mapping_expected.return_value = json.dumps(_TRUTH)
    model.generate_mapping.return_value = json.dumps({"jmespath": expressions})
    return model


def _red_for_overlay(staged: list[str]) -> tuple[bool, str]:
    return _OVERLAY.basename not in staged[0], "ok"


class TestLiteralCompanyMovesToAnOverlay(unittest.TestCase):
    def _assert_moved(self, root: Path) -> None:
        host = json.loads((root / "mappings" / f"{_HOST.basename}.json").read_text())
        self.assertNotIn("company_name", host["jmespath"])
        overlay = json.loads(
            (root / "mappings" / f"{_OVERLAY.basename}.json").read_text()
        )
        self.assertEqual(overlay["extends"], _HOST.basename)
        self.assertEqual(overlay["company_keys"], [_KEY])
        self.assertEqual(overlay["jmespath"], {"company_name": "'Mistral AI'"})
        expected = json.loads(
            (root / "fixtures" / _OVERLAY.basename / "expected.json").read_text()
        )
        self.assertEqual(expected["company_name"], "Mistral AI")

    def test_a_detail_task_publishes_host_and_overlay_in_one_call(self):
        worker, publisher = _worker()
        task = {
            "artifact": "mapping",
            "domain": _DOMAIN,
            "url": _URL,
            "body": json.dumps(_POSTING),
        }
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("llm.adapter_files._ADAPTERS_DIR", Path(tmp)),
            patch("llm.learning_task.LLMModel", return_value=_model(_EXPRESSIONS)),
        ):
            worker.process_task(json.dumps(task).encode(), "extraction_learning_tasks")
            self._assert_moved(Path(tmp))

        (call,) = publisher.publish.call_args_list
        self.assertEqual(call.kwargs["paths"], staged_paths(_HOST.basename, "mapping"))
        (step,) = call.kwargs["then"]
        self.assertEqual(step.paths, staged_paths(_OVERLAY.basename, "mapping"))
        self.assertEqual(step.adapter_type, "overlay")
        self.assertIn("overlay", call.kwargs["notes"])
        self.assertEqual(
            [c.args[0] for c in worker._run_adapter_tests.call_args_list],
            [
                staged_paths(_HOST.basename, "mapping"),
                staged_paths(_OVERLAY.basename, "mapping"),
            ],
        )

    def test_a_red_overlay_gate_is_red_in_the_published_step(self):
        worker, publisher = _worker()
        worker._run_adapter_tests = _red_for_overlay
        task = {
            "artifact": "mapping",
            "domain": _DOMAIN,
            "url": _URL,
            "body": json.dumps(_POSTING),
        }
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("llm.adapter_files._ADAPTERS_DIR", Path(tmp)),
            patch("llm.learning_task.LLMModel", return_value=_model(_EXPRESSIONS)),
        ):
            worker.process_task(json.dumps(task).encode(), "extraction_learning_tasks")

        call = publisher.publish.call_args.kwargs
        self.assertTrue(call["passed"])
        (step,) = call["then"]
        self.assertFalse(step.passed)

    def test_a_red_overlay_gate_makes_the_chained_detail_red(self):
        worker, _ = _worker()
        worker._run_adapter_tests = _red_for_overlay
        record = {
            "raw_content": json.dumps(_POSTING),
            "content_type": "application/json",
            "source_url": _URL,
        }
        worker._sample_postings = MagicMock(return_value=[record])
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("llm.adapter_files._ADAPTERS_DIR", Path(tmp)),
            patch("llm.learning_task.LLMModel", return_value=_model(_EXPRESSIONS)),
        ):
            step, _ = worker._chain_detail(
                _DOMAIN, _URL, _mapping_names(_DOMAIN, "index"), {"jobs": []}
            )

        self.assertFalse(step.passed)

    def test_a_chained_detail_carries_host_and_overlay_paths(self):
        worker, _ = _worker()
        record = {
            "raw_content": json.dumps(_POSTING),
            "content_type": "application/json",
            "source_url": _URL,
        }
        worker._sample_postings = MagicMock(return_value=[record])
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("llm.adapter_files._ADAPTERS_DIR", Path(tmp)),
            patch("llm.learning_task.LLMModel", return_value=_model(_EXPRESSIONS)),
        ):
            step, reason = worker._chain_detail(
                _DOMAIN, _URL, _mapping_names(_DOMAIN, "index"), {"jobs": []}
            )
            self._assert_moved(Path(tmp))

        self.assertEqual(reason, "")
        self.assertEqual(
            step.paths,
            [
                *staged_paths(_HOST.basename, "mapping"),
                *staged_paths(_OVERLAY.basename, "mapping"),
            ],
        )

    def test_a_company_read_from_the_posting_creates_no_overlay(self):
        worker, publisher = _worker()
        task = {
            "artifact": "mapping",
            "domain": _DOMAIN,
            "url": _URL,
            "body": json.dumps({**_POSTING, "org": "Mistral AI"}),
        }
        expressions = {**_EXPRESSIONS, "company_name": "org"}
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("llm.adapter_files._ADAPTERS_DIR", Path(tmp)),
            patch("llm.learning_task.LLMModel", return_value=_model(expressions)),
        ):
            worker.process_task(json.dumps(task).encode(), "extraction_learning_tasks")
            self.assertFalse(
                (Path(tmp) / "mappings" / f"{_OVERLAY.basename}.json").exists()
            )
        self.assertEqual(publisher.publish.call_args.kwargs["then"], [])


if __name__ == "__main__":
    unittest.main()
