import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from llm.mapping_learning import learn_mapping, paging_note

_JMESPATH = {"jmespath": {"postings": "jobs[]", "posting_url": "absolute_url"}}


def _document(count: int) -> dict:
    return {
        "jobs": [
            {"id": i, "absolute_url": f"https://acme.com/jobs/{i}", "pad": "A" * 40}
            for i in range(count)
        ]
    }


def _model(truth: dict) -> MagicMock:
    model = MagicMock()
    model.model_name = "acme-test-model"
    model.generate_mapping_expected.return_value = json.dumps(truth)
    model.generate_mapping.return_value = json.dumps(_JMESPATH)
    return model


def _learn(model: MagicMock, url: str, document: dict, num_ctx: str = "65536"):
    with (
        tempfile.TemporaryDirectory() as tmp,
        patch("llm.adapter_files._ADAPTERS_DIR", Path(tmp)),
        patch.dict(os.environ, {"INDEX_NUM_CTX": num_ctx}),
    ):
        names, _ = learn_mapping(model, "acme.com", url, document, "index")
        expected = json.loads(
            (Path(tmp) / "fixtures" / names.basename / "expected.json").read_text()
        )
        return expected, paging_note(names)


class TestNextPageEvidence(unittest.TestCase):
    def test_next_page_without_evidence_is_dropped(self):
        links = [f"https://acme.com/jobs/{i}" for i in range(3)]
        cases = {
            "ashby-shaped trimmed response citing nothing": (
                "https://acme.com/api/jobs",
                {
                    "job_links": links,
                    "next_page_url": "https://acme.com/api/jobs?offset=3",
                },
                "4608",
                False,
                "none: first page only",
            ),
            "evidence absent from the response and the url": (
                "https://acme.com/api/jobs",
                {
                    "job_links": links,
                    "next_page_url": "https://acme.com/api/jobs?cursor=x",
                    "next_page_evidence": "nextCursor",
                },
                "65536",
                False,
                "none: first page only",
            ),
            "microsoft-shaped url parameter": (
                "https://acme.com/api/jobs?start=0",
                {
                    "job_links": links,
                    "next_page_url": "https://acme.com/api/jobs?start=3",
                    "next_page_evidence": "start",
                },
                "65536",
                True,
                "`start`",
            ),
        }
        for label, (url, truth, num_ctx, kept, note) in cases.items():
            with self.subTest(label):
                expected, paging = _learn(_model(truth), url, _document(200), num_ctx)
                self.assertEqual("next_page_url" in expected, kept)
                self.assertIn(note, paging)

    def test_a_key_in_the_untrimmed_response_is_evidence(self):
        document = {**_document(3), "meta": {"nextCursor": "abc"}}
        truth = {
            "job_links": [f"https://acme.com/jobs/{i}" for i in range(3)],
            "next_page_url": "https://acme.com/api/jobs?cursor=abc",
            "next_page_evidence": "meta.nextCursor",
        }
        expected, paging = _learn(_model(truth), "https://acme.com/api/jobs", document)
        self.assertEqual(expected["next_page_url"], truth["next_page_url"])
        self.assertIn("meta.nextCursor", paging)

    def test_the_trim_notice_carries_the_untrimmed_posting_count(self):
        model = _model({"job_links": ["https://acme.com/jobs/0"]})
        _learn(model, "https://acme.com/api/jobs", _document(200), "4608")
        self.assertEqual(
            model.generate_mapping_expected.call_args.kwargs["untrimmed_count"], 200
        )
        self.assertEqual(
            model.generate_mapping.call_args.kwargs["untrimmed_count"], 200
        )


if __name__ == "__main__":
    unittest.main()
