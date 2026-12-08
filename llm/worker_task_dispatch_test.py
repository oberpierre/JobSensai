import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from llm.adapter_files import _adapter_names
from llm.learning_errors import TruthAgentUnreadable, UnlearnablePage
from llm.worker import LLMWorker


class TestProcessTask(unittest.TestCase):
    def setUp(self):
        self.mock_redis = MagicMock()
        self.mock_publisher = MagicMock()
        self.mock_publisher.publish.return_value = "https://github.com/acme/repo/pull/7"
        self.mock_publisher.has_existing_pr.return_value = False
        with patch("redis.Redis", return_value=self.mock_redis):
            self.worker = LLMWorker(
                redis_host="localhost",
                redis_port=6379,
                publisher=self.mock_publisher,
            )

    def test_process_task_discovery_routes_to_snapshot_flow(self):
        self.mock_redis.set.return_value = True

        # Orchestration only: the discovery flow generates then runs the suite once.
        self.worker._learn_discovery = MagicMock(
            return_value=(_adapter_names("newboard.com", "discovery"), "some-model")
        )
        self.worker._run_adapter_tests = MagicMock(return_value=(True, "PASSED"))
        self.worker.release_learning = MagicMock()

        task_payload = json.dumps(
            {
                "domain": "newboard.com",
                "url": "https://newboard.com/jobs",
                "html": "<html/>",
            }
        ).encode("utf-8")
        self.worker.process_task(task_payload, "discovery_learning_tasks")

        self.worker._learn_discovery.assert_called_once_with(
            "newboard.com", "https://newboard.com/jobs", "<html/>"
        )
        self.worker._run_adapter_tests.assert_called_once()
        self.worker.release_learning.assert_called_once_with(
            "newboard.com", "discovery"
        )

    def test_process_task_extraction_routes_to_snapshot_flow(self):
        self.mock_redis.set.return_value = True

        # The extraction queue drives the same generate-then-test-once flow.
        self.worker._learn_extraction = MagicMock(
            return_value=(_adapter_names("newboard.com", "extraction"), "some-model")
        )
        self.worker._run_adapter_tests = MagicMock(return_value=(True, "PASSED"))
        self.worker.release_learning = MagicMock()

        task_payload = json.dumps(
            {"url": "https://newboard.com/job/1", "html_content": "<html/>"}
        ).encode("utf-8")
        self.worker.process_task(task_payload, "extraction_learning_tasks")

        self.worker._learn_extraction.assert_called_once_with(
            "newboard.com", "https://newboard.com/job/1", "<html/>"
        )
        self.worker._run_adapter_tests.assert_called_once()
        self.worker.release_learning.assert_called_once_with(
            "newboard.com", "extraction"
        )

    def _run_extraction_task(self, passed: bool, test_output: str = "TEST LOG"):
        """Drive one extraction task past generation with a canned test result."""
        self.mock_redis.set.return_value = True
        self.worker._learn_extraction = MagicMock(
            return_value=(
                _adapter_names("newboard.com", "extraction"),
                "acme-test-model",
            )
        )
        self.worker._run_adapter_tests = MagicMock(return_value=(passed, test_output))

        task_payload = json.dumps(
            {"url": "https://newboard.com/job/1", "html_content": "<html/>"}
        ).encode("utf-8")
        return self.worker.process_task(task_payload, "extraction_learning_tasks")

    def _assert_lease_released(self):
        self.mock_redis.delete.assert_called_with(
            "LEARNING_IN_PROGRESS:extraction:newboard.com"
        )

    @patch("llm.worker.LLMModel")
    def test_publish_receives_the_model_that_ran_not_the_environment(
        self, mock_llm_cls
    ):
        """OLLAMA_MODEL names one model, and the LLMModel instance reports another,
        so a re-read of the variable at publish time would disagree with what ran.
        """
        self.mock_redis.set.return_value = True
        llm = mock_llm_cls.return_value
        llm.model_name = "qwen3.8:27b-mlx"
        llm.generate_expected.return_value = json.dumps(
            {"title": "Staff Engineer", "description": "We build things."}
        )
        llm.generate_code.return_value = "class NewboardComExtractionAdapter: pass"
        self.worker._run_adapter_tests = MagicMock(return_value=(True, "PASSED"))

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("llm.adapter_files._ADAPTERS_DIR", Path(tmp)),
            patch.dict(os.environ, {"OLLAMA_MODEL": "qwen3-coder:30b"}),
        ):
            (Path(tmp) / "base.py").write_text("class ExtractionAdapter: pass\n")
            task_payload = json.dumps(
                {"url": "https://newboard.com/job/1", "html_content": "<html/>"}
            ).encode("utf-8")
            self.worker.process_task(task_payload, "extraction_learning_tasks")

        kwargs = self.mock_publisher.publish.call_args.kwargs
        self.assertEqual(kwargs["model_name"], "qwen3.8:27b-mlx")

    def test_green_run_publishes_and_releases_the_lease(self):
        self._run_extraction_task(passed=True)

        kwargs = self.mock_publisher.publish.call_args.kwargs
        self.assertEqual(kwargs["basename"], "newboard_com_extraction_v1")
        self.assertEqual(kwargs["domain"], "newboard.com")
        self.assertEqual(kwargs["adapter_type"], "extraction")
        self.assertTrue(kwargs["passed"])
        # The suite's output travels to the publisher so it can land in the PR body.
        self.assertEqual(kwargs["test_output"], "TEST LOG")
        self.assertEqual(kwargs["model_name"], "acme-test-model")
        self.assertEqual(
            kwargs["paths"],
            [
                "adapters/adapters/newboard_com_extraction_v1.py",
                "adapters/adapters/newboard_com_extraction_v1_test.py",
                "adapters/adapters/fixtures/newboard_com_extraction_v1",
            ],
        )
        self._assert_lease_released()

    def test_red_run_still_publishes_for_review(self):
        """A failing suite should be opened as a draft PR, not dropped."""
        self._run_extraction_task(passed=False, test_output="FAILED: 1 test")

        kwargs = self.mock_publisher.publish.call_args.kwargs
        self.assertFalse(kwargs["passed"])
        self.assertEqual(kwargs["test_output"], "FAILED: 1 test")
        self._assert_lease_released()

    @patch("llm.learning_task.logger")
    def test_unlearnable_page_drops_the_task_without_publishing_or_requeueing(
        self, mock_logger
    ):
        """A truth agent that grounds nothing gets no PR: a requeue would only spin."""
        self.mock_redis.set.return_value = True
        exc = UnlearnablePage("truth agent grounded no title or description")
        self.worker._learn_extraction = MagicMock(side_effect=exc)
        self.worker._fetch_page = MagicMock(return_value="<html>rendered</html>")

        task_payload = json.dumps(
            {"url": "https://newboard.com/job/1", "html_content": "<html/>"}
        ).encode("utf-8")
        result = self.worker.process_task(task_payload, "extraction_learning_tasks")

        self.assertIs(result, False)
        self.worker._fetch_page.assert_called_once_with("https://newboard.com/job/1")
        self.mock_publisher.publish.assert_not_called()
        self.mock_redis.lpush.assert_not_called()
        self.mock_redis.delete.assert_not_called()
        # The dedicated handler names domain, url and adapter type at error level,
        # rather than the generic catch-all's "Unexpected error" with a stack trace.
        mock_logger.error.assert_called_once_with(
            "Learned nothing for domain=%s url=%s adapter_type=%s: %s",
            "newboard.com",
            "https://newboard.com/job/1",
            "extraction",
            exc,
        )

    @patch("llm.learning_task.logger")
    def test_truth_agent_unreadable_requeues_releases_and_backs_off(self, mock_logger):
        """Unlike UnlearnablePage, an unreadable reply is a transient model failure,
        not a fact about the page, so it goes back on the queue instead of being
        dropped, and the lease is released so a retry does not wait out the TTL."""
        self.mock_redis.set.return_value = True
        exc = TruthAgentUnreadable("truth agent reply could not be parsed")
        self.worker._learn_extraction = MagicMock(side_effect=exc)

        task_payload = json.dumps(
            {"url": "https://newboard.com/job/1", "html_content": "<html/>"}
        ).encode("utf-8")
        result = self.worker.process_task(task_payload, "extraction_learning_tasks")

        self.assertIs(result, True)
        self.mock_publisher.publish.assert_not_called()
        self.mock_redis.lpush.assert_called_once_with(
            "extraction_learning_tasks", task_payload
        )
        self._assert_lease_released()
        mock_logger.error.assert_called_once_with(
            "Truth agent reply unreadable for domain=%s url=%s adapter_type=%s: %s",
            "newboard.com",
            "https://newboard.com/job/1",
            "extraction",
            exc,
        )

    def test_unlearnable_page_holds_the_lease_instead_of_releasing_it(self):
        """No PR opens on this path, so nothing else suppresses the rest of a
        board's queued tasks, which means releasing the lease here would let each
        of them run a full truth-agent call before being dropped the same way.
        """
        self.mock_redis.set.return_value = True
        self.worker._learn_extraction = MagicMock(
            side_effect=UnlearnablePage("truth agent grounded no title")
        )
        self.worker.release_learning = MagicMock()

        task_payload = json.dumps(
            {"url": "https://newboard.com/job/1", "html_content": "<html/>"}
        ).encode("utf-8")
        self.worker.process_task(task_payload, "extraction_learning_tasks")

        self.worker.release_learning.assert_not_called()

    def test_failed_publish_releases_the_lease_so_the_next_crawl_retries(self):
        """No PR exists, so the gh check will not skip it next time."""
        self.mock_publisher.publish.return_value = None
        self._run_extraction_task(passed=True)
        self._assert_lease_released()

    def test_only_lease_marker_is_written(self):
        """Sets a lease to prevent concurrent adapter generations."""
        self._run_extraction_task(passed=True)
        set_keys = {call.args[0] for call in self.mock_redis.set.call_args_list}
        self.assertEqual(set_keys, {"LEARNING_IN_PROGRESS:extraction:newboard.com"})

    def test_existing_pr_skips_the_regeneration_run(self):
        """A open PR will prevent adapter generation like the lease."""
        self.mock_publisher.has_existing_pr.return_value = True
        self._run_extraction_task(passed=True)

        self.mock_publisher.has_existing_pr.assert_called_once_with(
            "newboard_com_extraction_v1",
            kind="adapter",
            board=(
                "newboard_com_v1",
                "adapters/adapters/newboard_com_extraction_v1.py",
            ),
        )
        self.worker._learn_extraction.assert_not_called()
        self.mock_publisher.publish.assert_not_called()
        # The lease is dropped, not held: it means "learning", not "recently checked".
        self._assert_lease_released()

    def test_has_existing_pr_receives_kind_adapter(self):
        """Checked apart from publish's kind so a mutation to this call site alone
        is caught."""
        self._run_extraction_task(passed=True)

        self.assertEqual(
            self.mock_publisher.has_existing_pr.call_args.kwargs["kind"], "adapter"
        )

    def test_publish_receives_kind_adapter(self):
        self._run_extraction_task(passed=True)

        self.assertEqual(
            self.mock_publisher.publish.call_args.kwargs["kind"], "adapter"
        )

    def test_has_existing_pr_and_publish_receive_the_same_kind(self):
        """Pins that both calls read one binding rather than agreeing by hand.

        The two assertions above pin today's value at each site separately, so
        they stop covering this the moment either site takes a second value.
        """
        self._run_extraction_task(passed=True)

        self.assertEqual(
            self.mock_publisher.has_existing_pr.call_args.kwargs["kind"],
            self.mock_publisher.publish.call_args.kwargs["kind"],
        )

    def test_unknown_pr_state_requeues_the_task(self):
        """A skip would lose the task entirely, whereas a requeue only delays it."""
        self.mock_publisher.has_existing_pr.return_value = None
        self.mock_redis.set.return_value = True
        self.worker._learn_extraction = MagicMock(
            return_value=(_adapter_names("newboard.com", "extraction"), "some-model")
        )
        self.worker._run_adapter_tests = MagicMock(return_value=(True, "TEST LOG"))

        task_payload = json.dumps(
            {"url": "https://newboard.com/job/1", "html_content": "<html/>"}
        ).encode("utf-8")
        result = self.worker.process_task(task_payload, "extraction_learning_tasks")

        self.mock_redis.lpush.assert_called_once_with(
            "extraction_learning_tasks", task_payload
        )
        self.assertIs(result, True)
        self.worker._learn_extraction.assert_not_called()
        self.mock_publisher.publish.assert_not_called()

    def test_unknown_pr_state_stops_the_worker_when_publish_becomes_unavailable(self):
        """A credential that dies mid-run must not requeue forever unchecked."""
        self.mock_publisher.has_existing_pr.return_value = None
        self.mock_publisher.can_publish.return_value = False
        self.mock_redis.set.return_value = True

        task_payload = json.dumps(
            {"url": "https://newboard.com/job/1", "html_content": "<html/>"}
        ).encode("utf-8")
        result = self.worker.process_task(task_payload, "extraction_learning_tasks")

        self.mock_redis.lpush.assert_called_once_with(
            "extraction_learning_tasks", task_payload
        )
        self.assertIs(result, True)
        self.assertFalse(self.worker.running)

    def test_known_pr_state_does_not_requeue(self):
        """A PR that already exists is work already done, so the task is dropped."""
        self.mock_publisher.has_existing_pr.return_value = True
        result = self._run_extraction_task(passed=True)

        self.mock_redis.lpush.assert_not_called()
        self.assertIs(result, False)
        self.worker._learn_extraction.assert_not_called()
        self.mock_publisher.publish.assert_not_called()
        self._assert_lease_released()

    def test_pr_check_happens_only_after_the_lease_is_won(self):
        """Concurrent pages of one board are absorbed by the lease, not by gh calls."""
        self.mock_redis.set.return_value = None  # lease already held
        task_payload = json.dumps(
            {"url": "https://newboard.com/job/1", "html_content": "<html/>"}
        ).encode("utf-8")
        self.worker.process_task(task_payload, "extraction_learning_tasks")

        self.mock_publisher.has_existing_pr.assert_not_called()

    @patch("llm.learning_task.logger")
    def test_process_task_no_domain_or_url(self, mock_logger):
        """Task with neither domain nor url must log an error and not touch Redis."""
        task_payload = json.dumps({}).encode("utf-8")
        self.worker.process_task(task_payload, "extraction_learning_tasks")

        self.assertTrue(mock_logger.error.called)
        self.assertEqual(self.mock_redis.set.call_count, 0)

    def test_process_task_domain_from_url(self):
        """Domain should be extracted from url when domain field is absent."""
        self.mock_redis.set.return_value = None  # Lock fails → early return

        task_payload = json.dumps(
            {"url": "http://newboard.com/job/1", "html": "<html/>"}
        ).encode("utf-8")
        self.worker.process_task(task_payload, "extraction_learning_tasks")

        self.mock_redis.set.assert_called_once_with(
            "LEARNING_IN_PROGRESS:extraction:newboard.com", "1", nx=True, ex=1800
        )

    def test_one_staged_list_reaches_the_gate_and_the_publisher(self):
        self.mock_redis.set.return_value = True
        self.worker._learn_discovery = MagicMock(
            return_value=(_adapter_names("acme.com", "discovery"), "some-model")
        )
        self.worker._run_adapter_tests = MagicMock(return_value=(True, "PASSED"))
        self.worker.release_learning = MagicMock()
        expected = [
            "adapters/adapters/acme_com_discovery_v1.py",
            "adapters/adapters/acme_com_discovery_v1_test.py",
            "adapters/adapters/fixtures/acme_com_discovery_v1",
        ]

        task_payload = json.dumps(
            {"domain": "acme.com", "url": "https://acme.com/jobs", "html": "<html/>"}
        ).encode("utf-8")
        self.worker.process_task(task_payload, "discovery_learning_tasks")

        self.worker._run_adapter_tests.assert_called_once_with(expected)
        self.assertEqual(
            self.mock_publisher.publish.call_args.kwargs["paths"], expected
        )

    @patch("llm.learning_task.logger")
    def test_process_task_already_learning(self, mock_logger):
        self.mock_redis.set.return_value = None

        task_payload = json.dumps(
            {"domain": "newboard.com", "url": "http://newboard.com/job/1"}
        ).encode("utf-8")
        self.worker.process_task(task_payload, "extraction_learning_tasks")

        mock_logger.info.assert_called_with(
            "Learning already in progress for domain: %s", "newboard.com"
        )
        self.mock_redis.set.assert_called_once()


if __name__ == "__main__":
    unittest.main()
