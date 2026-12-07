import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from llm import adapter_files
from llm.adapter_files import _mapping_names
from llm.worker import LLMWorker

_DOMAIN = "boards-api.acme.com"
_URL = "https://boards-api.acme.com/v1/jobs"
_NEXT = "https://boards-api.acme.com/v1/jobs?offset=3"
_INDEX = _mapping_names(_DOMAIN, "index")
_DETAIL = _mapping_names(_DOMAIN, "detail")


def _record(number: int, url: str) -> dict:
    return {
        "raw_content": json.dumps({"id": number}),
        "content_type": "application/json",
        "source_url": url,
    }


_PAGE_ONE = [_record(i, _URL) for i in (1, 2, 3)]


class TestNextPageProbe(unittest.TestCase):
    def _run(self, sample):
        redis = MagicMock()
        redis.set.return_value = True
        publisher = MagicMock()
        publisher.has_existing_pr.return_value = False
        with patch("redis.Redis", return_value=redis):
            worker = LLMWorker(publisher=publisher)
        at_gate: list[bool] = []
        worker._sample_postings = MagicMock(side_effect=sample)
        task = {
            "artifact": "mapping",
            "domain": _DOMAIN,
            "url": _URL,
            "body": json.dumps({"jobs": [{"id": 1}]}),
        }
        with tempfile.TemporaryDirectory() as tmp:

            def gate(paths):
                fixture = Path(tmp) / "fixtures" / _INDEX.basename / "expected.json"
                if fixture.exists():
                    at_gate.append("next_page_url" in json.loads(fixture.read_text()))
                return True, "PASSED"

            worker._run_adapter_tests = MagicMock(side_effect=gate)

            def learned(model, domain, url, document, mapping_type):
                if mapping_type == "index":
                    fixture = Path(tmp) / "fixtures" / _INDEX.basename
                    fixture.mkdir(parents=True)
                    (fixture / "expected.json").write_text(
                        json.dumps(
                            {
                                "url": _URL,
                                "job_links": ["https://acme.com/1"],
                                "next_page_url": _NEXT,
                                "next_page_evidence": "offset",
                            }
                        )
                    )
                    return _INDEX, "m"
                return _DETAIL, "m"

            with (
                patch.object(adapter_files, "_ADAPTERS_DIR", Path(tmp)),
                patch("llm.learning_task.LLMModel"),
                patch("llm.learning_task.learn_mapping", side_effect=learned),
                patch("llm.learning_task.company_note", return_value=""),
                patch("llm.learning_task.content_url_note", return_value=""),
            ):
                worker.process_task(
                    json.dumps(task).encode(), "discovery_learning_tasks"
                )
            expected = json.loads(
                (Path(tmp) / "fixtures" / _INDEX.basename / "expected.json").read_text()
            )
        return expected, publisher.publish.call_args.kwargs["notes"], at_gate[0]

    def test_next_page_returning_the_same_postings_is_dropped(self):
        def failing(url, path):
            if url == _NEXT:
                raise RuntimeError("timed out")
            return _PAGE_ONE

        cases = {
            "same postings": (lambda url, path: _PAGE_ONE, False, "none: first page"),
            "new postings": (
                lambda url, path: (
                    [_record(i, _NEXT) for i in (4, 5, 6)]
                    if url == _NEXT
                    else _PAGE_ONE
                ),
                True,
                "`offset`",
            ),
            "failing probe": (failing, True, "probe failed"),
        }
        for label, (sample, kept, note) in cases.items():
            with self.subTest(label):
                expected, notes, kept_at_gate = self._run(sample)
                self.assertEqual(kept_at_gate, kept)
                self.assertEqual("next_page_url" in expected, kept)
                self.assertEqual("next_page_evidence" in expected, kept)
                self.assertIn(note, notes)


if __name__ == "__main__":
    unittest.main()
