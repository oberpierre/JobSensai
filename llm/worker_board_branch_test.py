import json
import subprocess
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from llm.adapter_files import _adapter_names, _mapping_names
from llm.worker import LLMWorker
from publisher.publisher import Publisher


class _FakeGh:
    """Answers `gh pr list --head <branch>` from the files each branch's PR carries."""

    def __init__(self, files_by_branch: dict[str, list[str]]) -> None:
        self.files_by_branch = files_by_branch

    def __call__(self, *args: str) -> subprocess.CompletedProcess:
        branch = args[args.index("--head") + 1]
        if branch not in self.files_by_branch:
            found = "[]"
        elif args[args.index("--json") + 1] == "files":
            files = [{"path": p} for p in self.files_by_branch[branch]]
            found = json.dumps([{"files": files}])
        else:
            found = '[{"number":1}]'
        return subprocess.CompletedProcess([], 0, stdout=found, stderr="")


class TestBoardBranch(unittest.TestCase):
    def _run(self, queue: str, task: dict, existing: dict[str, list[str]]) -> MagicMock:
        redis = MagicMock()
        redis.set.return_value = True
        publisher = Publisher(repo_root=Path("/repo"))
        publisher.publish = MagicMock(return_value="https://github.com/a/b/pull/1")
        with patch("redis.Redis", return_value=redis):
            worker = LLMWorker(
                redis_host="localhost", redis_port=6379, publisher=publisher
            )
        worker._learn_discovery = MagicMock(
            return_value=(_adapter_names("newboard.com", "discovery"), "m")
        )
        worker._learn_extraction = MagicMock(
            return_value=(_adapter_names("newboard.com", "extraction"), "m")
        )
        worker._run_adapter_tests = MagicMock(return_value=(True, "PASSED"))
        with (
            patch.object(Publisher, "_gh", _FakeGh_for(existing)),
            patch("llm.learning_task.learn_mapping") as learn_mapping,
        ):
            names = _mapping_names("newboard.com", task.get("_mapping", "index"))
            learn_mapping.return_value = (names, "m")
            task = {k: v for k, v in task.items() if k != "_mapping"}
            worker.process_task(json.dumps(task).encode(), queue)
        return publisher.publish

    def test_board_and_legacy_branches_both_count_as_published(self):
        discovery = {
            "domain": "newboard.com",
            "url": "https://newboard.com/jobs",
            "html": "<html/>",
        }
        publish = self._run("discovery_learning_tasks", discovery, {})
        kwargs = publish.call_args.kwargs
        self.assertEqual(kwargs["basename"], "newboard_com_v1")
        self.assertEqual(kwargs["kind"], "adapter")
        self.assertIn("adapters/adapters/newboard_com_discovery_v1.py", kwargs["paths"])
        self.assertEqual(
            Publisher(repo_root=Path("/")).branch_for(kwargs["basename"], "adapter"),
            "feature/adapter-newboard_com_v1",
        )

        for existing in (
            "feature/adapter-newboard_com_v1",
            "feature/adapter-newboard_com_discovery_v1",
        ):
            with self.subTest(discovery_pr=existing):
                publish = self._run(
                    "discovery_learning_tasks", discovery, {existing: []}
                )
                publish.assert_not_called()

        index = {
            "artifact": "mapping",
            "domain": "newboard.com",
            "url": "https://newboard.com/api",
            "body": json.dumps({"jobs": []}),
        }
        for existing in (
            "feature/mapping-newboard_com_v1",
            "feature/mapping-newboard_com_index_v1",
        ):
            with self.subTest(index_pr=existing):
                publish = self._run("discovery_learning_tasks", index, {existing: []})
                publish.assert_not_called()
        publish = self._run("discovery_learning_tasks", index, {})
        self.assertEqual(publish.call_args.kwargs["basename"], "newboard_com_v1")
        self.assertEqual(publish.call_args.kwargs["kind"], "mapping")

        extraction = {"url": "https://newboard.com/job/1", "html_content": "<html/>"}
        detail = {
            "artifact": "mapping",
            "domain": "newboard.com",
            "url": "https://newboard.com/api/1",
            "body": json.dumps({"title": "x"}),
            "_mapping": "detail",
        }
        for queue, task, existing in (
            (
                "extraction_learning_tasks",
                extraction,
                "feature/adapter-newboard_com_extraction_v1",
            ),
            (
                "extraction_learning_tasks",
                detail,
                "feature/mapping-newboard_com_detail_v1",
            ),
        ):
            with self.subTest(detail_pr=existing):
                publish = self._run(queue, task, {existing: []})
                publish.assert_not_called()
        publish = self._run("extraction_learning_tasks", extraction, {})
        self.assertEqual(
            publish.call_args.kwargs["basename"], "newboard_com_extraction_v1"
        )

    def test_a_board_pr_skips_a_detail_task_only_when_it_carries_the_detail(self):
        extraction = {"url": "https://newboard.com/job/1", "html_content": "<html/>"}
        detail = {
            "artifact": "mapping",
            "domain": "newboard.com",
            "url": "https://newboard.com/api/1",
            "body": json.dumps({"title": "x"}),
            "_mapping": "detail",
        }
        adapter_board = "feature/adapter-newboard_com_v1"
        mapping_board = "feature/mapping-newboard_com_v1"
        index_adapter = "adapters/adapters/newboard_com_discovery_v1.py"
        index_mapping = "adapters/adapters/mappings/newboard_com_index_v1.json"
        for task, board, index_path, detail_path in (
            (
                extraction,
                adapter_board,
                index_adapter,
                "adapters/adapters/newboard_com_extraction_v1.py",
            ),
            (
                detail,
                mapping_board,
                index_mapping,
                "adapters/adapters/mappings/newboard_com_detail_v1.json",
            ),
        ):
            with self.subTest(task=board):
                publish = self._run(
                    "extraction_learning_tasks", task, {board: [index_path]}
                )
                publish.assert_called_once()
                publish = self._run(
                    "extraction_learning_tasks",
                    task,
                    {board: [index_path, detail_path]},
                )
                publish.assert_not_called()


def _FakeGh_for(existing: dict[str, list[str]]):
    fake = _FakeGh(existing)
    return lambda self, *args: fake(*args)


if __name__ == "__main__":
    unittest.main()
