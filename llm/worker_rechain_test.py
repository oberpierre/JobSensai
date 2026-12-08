import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from llm import adapter_files
from llm.adapter_files import _adapter_names, _mapping_names, staged_paths
from llm.worker import LLMWorker
from publisher.publisher import FollowOn, Publisher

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
            _URL, adapter_files._mapping_path(_INDEX), render=False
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
        ((index_passed, _, step, _),) = publisher.worked
        self.assertTrue(index_passed)
        self.assertIsInstance(step, FollowOn)
        self.assertEqual(step.paths, staged_paths(_DETAIL.basename, "mapping"))
        publisher.publish.assert_not_called()

    def test_the_reason_a_chain_learned_nothing_reaches_the_publisher(self):
        worker, publisher = _worker(rechainable=True)
        worker._chain_detail = MagicMock(return_value=(None, "other host"))

        _process(worker)

        ((_, _, step, reason),) = publisher.worked
        self.assertIsNone(step)
        self.assertEqual(reason, "other host")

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
            url, adapter_files._adapter_path(discovery), render=False
        )
        worker._learn_extraction.assert_called_once_with(
            domain, record["source_url"], record["raw_content"], rendered=False
        )
        ((index_passed, _, step, _),) = publisher.worked
        self.assertTrue(index_passed)
        self.assertEqual(step.adapter_type, "extraction")
        self.assertEqual(step.paths, staged_paths(extraction.basename, "adapter"))
        self.assertEqual(
            worker._run_adapter_tests.call_args_list[0].args[0],
            staged_paths(discovery.basename, "adapter"),
        )
        publisher.publish.assert_not_called()


_BOARD_BRANCH = "feature/mapping-boards_api_acme_com_v1"
_GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "Tester",
    "GIT_AUTHOR_EMAIL": "tester@example.test",
    "GIT_COMMITTER_NAME": "Tester",
    "GIT_COMMITTER_EMAIL": "tester@example.test",
}


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=True
    )
    return done.stdout.strip()


class TestTriedHead(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, _GIT_ENV)
        env.start()
        self.addCleanup(env.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        origin, seed, self.clone = root / "o.git", root / "seed", root / "clone"
        _git(root, "init", "-q", "--bare", "-b", "main", str(origin))
        _git(root, "clone", "-q", str(origin), str(seed))
        _git(seed, "checkout", "-q", "-b", "main")
        (seed / "a.txt").write_text("base\n")
        _git(seed, "add", "a.txt")
        _git(seed, "commit", "-q", "-m", "base")
        _git(seed, "push", "-q", "origin", "main")
        _git(seed, "checkout", "-q", "-b", _BOARD_BRANCH)
        (seed / "fix.txt").write_text("fix\n")
        _git(seed, "add", "fix.txt")
        _git(seed, "commit", "-q", "-m", "a person fixes the index")
        self.head = _git(seed, "rev-parse", "HEAD")
        _git(seed, "push", "-q", "origin", _BOARD_BRANCH)
        _git(root, "clone", "-q", "-b", "main", str(origin), str(self.clone))

    def _gh(self, comments: list[str]):
        def gh(_self, *args: str) -> subprocess.CompletedProcess:
            out = ""
            if args[:2] == ("pr", "list") and "number" in args:
                out = json.dumps([{"number": 1}])
            elif args[:2] == ("pr", "list"):
                pr = {
                    "files": [{"path": "index.json"}],
                    "comments": [{"body": c} for c in comments],
                }
                out = json.dumps([pr])
            return subprocess.CompletedProcess([], 0, stdout=out, stderr="")

        return gh

    def _run(self, comments: list[str]) -> tuple[MagicMock, MagicMock]:
        redis = MagicMock()
        redis.set.return_value = True
        with patch("redis.Redis", return_value=redis):
            worker = LLMWorker(
                publisher=Publisher(repo_root=self.clone, base_branch="main")
            )
        worker._sample_postings = MagicMock(return_value=[_RECORD])
        worker._run_adapter_tests = MagicMock(return_value=(True, "PASSED"))
        with (
            patch.object(Publisher, "_gh", self._gh(comments)),
            patch("llm.learning_task.LLMModel") as model,
            patch("llm.learning_task.learn_mapping", return_value=(_DETAIL, "m")),
            patch("llm.learning_task.company_note", return_value=""),
        ):
            worker.process_task(json.dumps(_TASK).encode(), "discovery_learning_tasks")
        return model, worker._sample_postings

    def test_a_tried_head_is_not_rechained(self):
        model, sample = self._run([f"Rechain tried {self.head}: nothing learned"])

        model.assert_not_called()
        sample.assert_not_called()

    def test_an_untried_head_is_rechained(self):
        _, sample = self._run([f"Rechain tried {'0' * 40}: nothing learned"])

        sample.assert_called_once()


if __name__ == "__main__":
    unittest.main()
