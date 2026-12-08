import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from llm import adapter_files
from llm.adapter_files import _adapter_names
from llm.worker import LLMWorker

_DOMAIN = "jobs.acme.com"
_URL = "https://jobs.acme.com/listing"
_INDEX_HTML = "<html><a href='/job/1'>Engineer</a></html>"
_SOURCE = "https://jobs.acme.com/job/1"
_SHELL = "<html><body><nav>Careers</nav></body></html>"
_POSTING = "<html><body><h1>Staff Engineer</h1><p>We build things.</p></body></html>"
_ADAPTER = (
    "class JobsAcmeComExtractionAdapter(ExtractionAdapter):\n"
    '    """Reads Acme."""\n\n'
    '    domains = ["jobs.acme.com"]\n'
)


def _record(body: str) -> dict:
    return {"raw_content": body, "content_type": "text/html", "source_url": _SOURCE}


def _expected(kind: str, html: str, url: str) -> str:
    if "Staff Engineer" not in html:
        return json.dumps({"title": "", "description": ""})
    return json.dumps({"title": "Staff Engineer", "description": "We build things."})


class TestRenderedChain(unittest.TestCase):
    def _run(self, rendered_body: str) -> MagicMock:
        redis = MagicMock()
        redis.set.return_value = True
        publisher = MagicMock()
        publisher.has_existing_pr.return_value = False
        publisher.publish.return_value = "https://github.com/acme/repo/pull/9"
        with patch("redis.Redis", return_value=redis):
            worker = LLMWorker(publisher=publisher)
        worker._run_adapter_tests = MagicMock(return_value=(True, "PASSED"))
        worker._learn_discovery = MagicMock(
            return_value=(_adapter_names(_DOMAIN, "discovery"), "m")
        )

        def sample(start_url, index_path, render=False):
            return [_record(rendered_body if render else _SHELL)] * 3

        worker._sample_postings = MagicMock(side_effect=sample)
        task = {"domain": _DOMAIN, "url": _URL, "html": _INDEX_HTML}
        with patch("llm.worker.LLMModel") as model_cls:
            llm = model_cls.return_value
            llm.generate_expected.side_effect = _expected
            llm.generate_code.return_value = _ADAPTER
            llm.model_name = "m"
            worker.process_task(json.dumps(task).encode(), "discovery_learning_tasks")
        self.worker = worker
        return worker.publisher.publish.call_args.kwargs

    def test_chain_learns_a_rendered_detail_after_an_empty_shell(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("llm.adapter_files._ADAPTERS_DIR", Path(tmp)),
        ):
            (Path(tmp) / "base.py").write_text("class ExtractionAdapter: pass\n")
            kwargs = self._run(_POSTING)
            names = _adapter_names(_DOMAIN, "extraction")

            (first, second) = self.worker._sample_postings.call_args_list
            self.assertEqual(len(first.args), 2)
            self.assertIs(first.kwargs["render"], False)
            self.assertTrue(second.kwargs["render"])
            (follow_on,) = kwargs["then"]
            self.assertEqual(follow_on.adapter_type, "extraction")
            self.assertNotIn("unchained", kwargs)
            source = adapter_files._adapter_path(names).read_text()
            self.assertIn("    rendered = True\n", source)
            self.assertIn('"""Reads Acme."""', source)
            fixtures = Path(tmp) / "fixtures" / names.basename
            expected = json.loads((fixtures / "expected.json").read_text())
            self.assertIs(expected["rendered"], True)

    def test_a_page_that_grounds_nothing_even_rendered_publishes_the_index_alone(
        self,
    ):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("llm.adapter_files._ADAPTERS_DIR", Path(tmp)),
        ):
            (Path(tmp) / "base.py").write_text("class ExtractionAdapter: pass\n")
            kwargs = self._run(_SHELL)

            self.assertEqual(kwargs["then"], [])
            self.assertIn("grounded no title", kwargs["unchained"])
            self.assertIn("rendering", kwargs["unchained"])
            self.assertTrue(self.worker._sample_postings.call_args.kwargs["render"])


class TestStandaloneRenderedExtraction(unittest.TestCase):
    def _run(self, page_body: str | Exception) -> LLMWorker:
        redis = MagicMock()
        redis.set.return_value = True
        publisher = MagicMock()
        publisher.has_existing_pr.return_value = False
        publisher.publish.return_value = "https://github.com/acme/repo/pull/9"
        with patch("redis.Redis", return_value=redis):
            worker = LLMWorker(publisher=publisher)
        worker._run_adapter_tests = MagicMock(return_value=(True, "PASSED"))
        if isinstance(page_body, Exception):
            worker._fetch_page = MagicMock(side_effect=page_body)
        else:
            worker._fetch_page = MagicMock(return_value=page_body)
        task = {"url": _SOURCE, "html_content": _SHELL}
        with patch("llm.worker.LLMModel") as model_cls:
            llm = model_cls.return_value
            llm.generate_expected.side_effect = _expected
            llm.generate_code.return_value = _ADAPTER
            llm.model_name = "m"
            self.requeued = worker.process_task(
                json.dumps(task).encode(), "extraction_learning_tasks"
            )
        return worker

    def test_standalone_extraction_renders_its_own_page_once(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("llm.adapter_files._ADAPTERS_DIR", Path(tmp)),
        ):
            (Path(tmp) / "base.py").write_text("class ExtractionAdapter: pass\n")
            worker = self._run(_POSTING)
            names = _adapter_names(_DOMAIN, "extraction")

            worker._fetch_page.assert_called_once_with(_SOURCE)
            source = adapter_files._adapter_path(names).read_text()
            self.assertIn("    rendered = True\n", source)
            worker.publisher.publish.assert_called_once()
            worker.redis_client.delete.assert_called_once_with(
                f"LEARNING_IN_PROGRESS:extraction:{_DOMAIN}"
            )

    def test_a_standalone_page_that_grounds_nothing_even_rendered_holds_the_lease(
        self,
    ):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("llm.adapter_files._ADAPTERS_DIR", Path(tmp)),
        ):
            (Path(tmp) / "base.py").write_text("class ExtractionAdapter: pass\n")
            worker = self._run(_SHELL)

            worker._fetch_page.assert_called_once_with(_SOURCE)
            worker.publisher.publish.assert_not_called()
            worker.redis_client.delete.assert_not_called()
            self.assertFalse(list(Path(tmp).glob("*extraction*")))

    def test_a_failed_rendered_fetch_holds_the_lease(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("llm.adapter_files._ADAPTERS_DIR", Path(tmp)),
        ):
            (Path(tmp) / "base.py").write_text("class ExtractionAdapter: pass\n")
            worker = self._run(TimeoutError("sampler timed out"))

            worker._fetch_page.assert_called_once_with(_SOURCE)
            worker.publisher.publish.assert_not_called()
            worker.redis_client.delete.assert_not_called()
            self.assertFalse(list(Path(tmp).glob("*extraction*")))


if __name__ == "__main__":
    unittest.main()
