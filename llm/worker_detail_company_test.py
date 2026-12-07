import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from llm.adapter_files import _mapping_names, _write_mapping
from llm.worker import LLMWorker

_DOMAIN = "careers.acme.com"
_URL = "https://careers.acme.com/api/position_details?id=1"
_POSTING = {"name": "Engineer", "jobDescription": "<p>Build things</p>"}


class _RecordingPublisher:
    def __init__(self) -> None:
        self.published: list[dict] = []

    def has_existing_pr(self, basename: str, kind: str, also=(), board=None) -> bool:
        return False

    def can_publish(self) -> bool:
        return True

    def publish(self, **kwargs) -> str:
        self.published.append(kwargs)
        return "https://github.com/acme/repo/pull/9"


def _model(truth: dict, jmespath: dict) -> MagicMock:
    model = MagicMock()
    model.model_name = "acme-test-model"
    model.generate_mapping_expected.return_value = json.dumps(truth)
    model.generate_mapping.return_value = json.dumps({"jmespath": jmespath})
    return model


class TestDetailMappingNamesItsCompany(unittest.TestCase):
    def _learn(self, truth: dict, jmespath: dict, posting: dict = _POSTING) -> dict:
        publisher = _RecordingPublisher()
        redis = MagicMock()
        redis.set.return_value = True
        with patch("redis.Redis", return_value=redis):
            worker = LLMWorker(
                redis_host="localhost", redis_port=6379, publisher=publisher
            )
        worker._run_adapter_tests = MagicMock(return_value=(True, "PASSED"))
        task = {
            "artifact": "mapping",
            "domain": _DOMAIN,
            "url": _URL,
            "body": json.dumps(posting),
        }
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("llm.adapter_files._ADAPTERS_DIR", Path(tmp)),
            patch("llm.learning_task.LLMModel", return_value=_model(truth, jmespath)),
        ):
            worker.process_task(
                json.dumps(task).encode("utf-8"), "extraction_learning_tasks"
            )
        self.assertEqual(len(publisher.published), 1)
        return publisher.published[0]

    _TRUTH = {
        "title": "Engineer",
        "description_source": {"field": "jobDescription", "html_escaped": False},
    }
    _EXPRESSIONS = {"title": "name", "description": "markdown(jobDescription)"}

    def test_detail_mapping_names_its_inferred_company_in_the_pr_body(self):
        published = self._learn(
            {**self._TRUTH, "company_name": "Acme"},
            {**self._EXPRESSIONS, "company_name": "'Acme'"},
        )
        self.assertIn("literal `Acme`", published["notes"])

    def test_a_company_only_the_code_agent_inferred_is_named_in_the_note(self):
        published = self._learn(
            self._TRUTH, {**self._EXPRESSIONS, "company_name": "'Acme'"}
        )
        self.assertIn("literal `Acme`", published["notes"])

    def test_a_company_read_from_the_posting_adds_no_note(self):
        published = self._learn(
            {**self._TRUTH, "company_name": "Acme"},
            {**self._EXPRESSIONS, "company_name": "employer"},
            posting={**_POSTING, "employer": "Acme"},
        )
        self.assertEqual(published["notes"], "")

    def test_a_company_read_from_the_source_url_adds_no_note(self):
        published = self._learn(
            {**self._TRUTH, "company_name": "1"},
            {**self._EXPRESSIONS, "company_name": "request_param('id')"},
        )
        self.assertEqual(published["notes"], "")

    def test_a_company_path_matching_nothing_is_named_in_the_note(self):
        published = self._learn(
            {**self._TRUTH, "company_name": "Acme"},
            {**self._EXPRESSIONS, "company_name": "employer"},
        )
        self.assertIn("grounded the company `Acme`", published["notes"])

    def test_a_posting_stating_no_company_is_published_with_a_note_saying_so(self):
        published = self._learn(self._TRUTH, {**self._EXPRESSIONS})
        self.assertIn("Neither agent found a company", published["notes"])

    def test_a_grounded_company_the_mapping_omits_is_named_in_the_note(self):
        published = self._learn(
            {**self._TRUTH, "company_name": "Acme"}, {**self._EXPRESSIONS}
        )
        self.assertIn("grounded the company `Acme`", published["notes"])
        self.assertNotIn("Neither agent", published["notes"])

    def test_an_unreadable_mapping_says_its_company_could_not_be_checked(self):
        with patch("llm.learning_task.learn_mapping", side_effect=self._write_junk):
            published = self._learn({}, {})
        self.assertIn("could not be checked", published["notes"])

    @staticmethod
    def _write_junk(model, domain, url, document, mapping_type):
        names = _mapping_names(domain, mapping_type)
        _write_mapping(names, "{not json")
        return names, "m"


if __name__ == "__main__":
    unittest.main()
