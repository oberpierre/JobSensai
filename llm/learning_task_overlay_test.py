import json
import unittest
from unittest.mock import MagicMock, patch

from llm.adapter_files import _mapping_names
from llm.worker import LLMWorker

_DOMAIN = "api.ashbyhq.com"
_KEY = "api.ashbyhq.com/posting-api/job-board/mistral"
_URL = f"https://{_KEY}?includeCompensation=true"
_EXPECTED_BASENAME = "api_ashbyhq_com_posting_api_job_board_mistral_overlay_v1"
_QUEUE = "extraction_learning_tasks"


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

    def test_overlay_without_a_pr_releases_the_lease_and_learns_no_mapping(self):
        self.mock_redis.set.return_value = True
        self.mock_publisher.has_existing_pr.return_value = False
        with patch("llm.learning_task.learn_mapping") as mock_learn:
            result = self.worker.process_task(self._payload(), _QUEUE)
        self.assertIs(result, False)
        mock_learn.assert_not_called()
        self.mock_publisher.publish.assert_not_called()
        self.mock_redis.delete.assert_called_with(
            f"LEARNING_IN_PROGRESS:overlay:{_KEY}"
        )

    def test_unknown_pr_state_requeues_the_overlay_task(self):
        self.mock_redis.set.return_value = True
        self.mock_publisher.has_existing_pr.return_value = None
        payload = self._payload()
        self.assertIs(self.worker.process_task(payload, _QUEUE), True)
        self.mock_redis.lpush.assert_called_once_with(_QUEUE, payload)


if __name__ == "__main__":
    unittest.main()
