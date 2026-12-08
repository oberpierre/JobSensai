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
_EXPECTED_BASENAME = "api_ashbyhq_com_posting_api_job_board_mistral_overlay_v1"
_QUEUE = "extraction_learning_tasks"
_HOST_MAPPING = {
    "version": 1,
    "type": "detail",
    "domains": [_DOMAIN],
    "jmespath": {
        "title": "title",
        "company_name": "company",
        "locations": "[address]",
        "description": "descriptionPlain",
    },
}
_POSTING = {
    "title": "Engineer",
    "address": "Remote",
    "descriptionPlain": "Build things",
}


class TestOverlayTask(unittest.TestCase):
    def setUp(self):
        self.mock_redis = MagicMock()
        self.mock_publisher = MagicMock()
        self.mock_publisher.has_existing_pr.return_value = True
        with patch("redis.Redis", return_value=self.mock_redis):
            self.worker = LLMWorker(
                redis_host="localhost", redis_port=6379, publisher=self.mock_publisher
            )

    def _payload(self, **overrides) -> bytes:
        task = {
            "artifact": "overlay",
            "domain": _DOMAIN,
            "url": _URL,
            "body": json.dumps({"jobs": []}),
            "extends": "api_ashbyhq_com_detail_v1",
            "company_key": _KEY,
        }
        task.update(overrides)
        task = {key: value for key, value in task.items() if value != "<absent>"}
        return json.dumps(task).encode("utf-8")

    def _assert_dropped_without_a_lease(self, payload: bytes, queue: str = _QUEUE):
        result = self.worker.process_task(payload, queue)
        self.assertIs(result, False)
        self.mock_redis.set.assert_not_called()
        self.mock_redis.lpush.assert_not_called()
        self.mock_publisher.has_existing_pr.assert_not_called()

    def test_overlay_missing_extends_is_dropped_before_the_lease(self):
        self._assert_dropped_without_a_lease(self._payload(extends="<absent>"))

    def test_overlay_missing_company_key_is_dropped_before_the_lease(self):
        self._assert_dropped_without_a_lease(self._payload(company_key="<absent>"))

    def test_mapping_carrying_extends_is_dropped_before_the_lease(self):
        self._assert_dropped_without_a_lease(
            self._payload(artifact="mapping", company_key="<absent>")
        )

    def test_mapping_carrying_company_key_is_dropped_before_the_lease(self):
        self._assert_dropped_without_a_lease(
            self._payload(artifact="mapping", extends="<absent>")
        )

    def test_overlay_on_the_discovery_queue_is_dropped_before_the_lease(self):
        self._assert_dropped_without_a_lease(
            self._payload(), "discovery_learning_tasks"
        )

    def test_company_key_on_another_host_is_dropped_before_the_lease(self):
        self._assert_dropped_without_a_lease(self._payload(domain="api.lever.co"))

    def test_overlay_with_an_unknown_artifact_value_is_dropped(self):
        self._assert_dropped_without_a_lease(self._payload(artifact="overlays"))

    def test_a_dropped_overlay_task_is_logged_as_an_overlay(self):
        for overrides in ({"body": ""}, {"body": "not json"}, {"url": ""}):
            with self.subTest(overrides=overrides):
                with self.assertLogs("llm.learning_task", level="ERROR") as logs:
                    self.worker.process_task(self._payload(**overrides), _QUEUE)
                self.assertIn("Dropping overlay task", logs.output[0])

    def test_overlay_leases_by_company_key_and_names_its_artifact(self):
        self.mock_redis.set.return_value = True
        self.worker.process_task(self._payload(), _QUEUE)
        self.assertEqual(
            self.mock_redis.set.call_args.args[0],
            f"LEARNING_IN_PROGRESS:overlay:{_KEY}",
        )
        self.assertEqual(_mapping_names(_KEY, "overlay").basename, _EXPECTED_BASENAME)

    def test_existing_overlay_pr_drops_the_task_and_releases_the_lease(self):
        self.mock_redis.set.return_value = True
        result = self.worker.process_task(self._payload(), _QUEUE)
        self.assertIs(result, False)
        call = self.mock_publisher.has_existing_pr.call_args
        self.assertEqual(call.args[0], _EXPECTED_BASENAME)
        self.assertEqual(call.kwargs["kind"], "mapping")
        self.assertNotIn("board", call.kwargs)
        self.mock_redis.delete.assert_called_with(
            f"LEARNING_IN_PROGRESS:overlay:{_KEY}"
        )
        self.mock_publisher.publish.assert_not_called()

    def _learn_with_fakes(
        self,
        truth: dict,
        overlay_reply: dict,
        posting: dict = _POSTING,
        host_mapping: dict = _HOST_MAPPING,
    ):
        self.mock_redis.set.return_value = True
        self.mock_publisher.has_existing_pr.return_value = False
        self.mock_publisher.publish.return_value = "https://example/pr/1"
        model = MagicMock()
        model.model_name = "fake-model"
        model.generate_mapping_expected.return_value = json.dumps(truth)
        model.generate_overlay.return_value = json.dumps(overlay_reply)
        self.worker._run_adapter_tests = MagicMock(return_value=(True, "ok"))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "mappings").mkdir()
            (root / "mappings" / "api_ashbyhq_com_detail_v1.json").write_text(
                json.dumps(host_mapping)
            )
            with (
                patch("llm.adapter_files._ADAPTERS_DIR", root),
                patch("llm.learning_task.LLMModel", return_value=model),
            ):
                result = self.worker.process_task(
                    self._payload(body=json.dumps(posting)), _QUEUE
                )
            fixtures = root / "fixtures" / _EXPECTED_BASENAME
            if not (fixtures / "expected.json").exists():
                return result, model, {}
            written = {
                "overlay": json.loads(
                    (root / "mappings" / f"{_EXPECTED_BASENAME}.json").read_text()
                ),
                "expected": json.loads((fixtures / "expected.json").read_text()),
                "fixture": json.loads((fixtures / "detail.json").read_text()),
                "test": (root / f"{_EXPECTED_BASENAME}_test.py").read_text(),
            }
        return result, model, written

    def test_overlay_learns_every_differing_field_and_publishes_its_paths(self):
        truth = {
            "title": "Engineer",
            "company_name": "Mistral AI",
            "locations": ["Paris"],
            "description_source": {"field": "descriptionPlain", "html_escaped": False},
        }
        result, model, written = self._learn_with_fakes(
            truth,
            {"jmespath": {"company_name": "'Mistral AI'", "locations": "[location]"}},
        )
        self.assertIs(result, False)
        fields = model.generate_overlay.call_args.args[3]
        self.assertEqual(fields, ["company_name", "locations"])
        self.assertEqual(
            written["overlay"],
            {
                "jmespath": {
                    "company_name": "'Mistral AI'",
                    "locations": "[location]",
                },
                "version": 1,
                "type": "overlay",
                "extends": "api_ashbyhq_com_detail_v1",
                "company_keys": [_KEY],
            },
        )
        self.assertEqual(written["fixture"], _POSTING)
        self.assertEqual(written["expected"]["company_name"], "Mistral AI")
        self.assertEqual(written["expected"]["url"], _URL)
        self.assertIn("DetailMappingSnapshotTest", written["test"])
        call = self.mock_publisher.publish.call_args.kwargs
        self.assertEqual(call["basename"], _EXPECTED_BASENAME)
        self.assertEqual(call["kind"], "mapping")
        self.assertEqual(call["adapter_type"], "overlay")
        self.assertEqual(call["paths"], staged_paths(_EXPECTED_BASENAME, "mapping"))
        self.mock_redis.delete.assert_called_with(
            f"LEARNING_IN_PROGRESS:overlay:{_KEY}"
        )

    def test_overlay_overrides_a_company_the_posting_never_states(self):
        truth = {
            "title": "Engineer",
            "locations": ["Paris"],
            "description_source": {"field": "descriptionPlain", "html_escaped": False},
        }
        _, model, _ = self._learn_with_fakes(
            truth, {"jmespath": {"company_name": "'Mistral AI'"}}
        )
        self.assertEqual(
            model.generate_overlay.call_args.args[3], ["company_name", "locations"]
        )

    def test_a_host_mapping_that_raises_on_the_posting_holds_the_lease(self):
        truth = {
            "title": "Engineer",
            "locations": ["Paris"],
            "description_source": {"field": "descriptionPlain", "html_escaped": False},
        }
        raising = {
            **_HOST_MAPPING,
            "jmespath": {**_HOST_MAPPING["jmespath"], "company_name": "abs(title)"},
        }
        result, model, _ = self._learn_with_fakes(
            truth, {"jmespath": {}}, host_mapping=raising
        )
        self.assertIs(result, False)
        model.generate_overlay.assert_not_called()
        self.mock_redis.delete.assert_not_called()

    def test_overlay_is_not_learned_when_the_host_mapping_already_agrees(self):
        truth = {
            "title": "Engineer",
            "company_name": "Acme",
            "locations": ["Remote"],
            "description_source": {"field": "descriptionPlain", "html_escaped": False},
        }
        posting = {**_POSTING, "company": "Acme"}
        result, model, _ = self._learn_with_fakes(truth, {"jmespath": {}}, posting)
        self.assertIs(result, False)
        model.generate_overlay.assert_not_called()
        self.mock_publisher.publish.assert_not_called()

    def test_unknown_pr_state_requeues_the_overlay_task(self):
        self.mock_redis.set.return_value = True
        self.mock_publisher.has_existing_pr.return_value = None
        payload = self._payload()
        self.assertIs(self.worker.process_task(payload, _QUEUE), True)
        self.mock_redis.lpush.assert_called_once_with(_QUEUE, payload)


if __name__ == "__main__":
    unittest.main()
