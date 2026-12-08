"""Detail snapshot tests evaluate the mapping Silver would use for the fixture's URL."""

import json
import tempfile
import unittest
from pathlib import Path

from adapters.adapters.snapshot import DetailMappingSnapshotTest

_HOST_BASENAME = "feed_detail_v1"
_OVERLAY_BASENAME = "feed_acme_overlay_v1"
_URL = "https://feed.example.com/boards/acme/jobs/1"

# The host mapping reads no company, so only an overlay can supply one.
_HOST = {
    "version": 1,
    "type": "detail",
    "domains": ["feed.example.com"],
    "jmespath": {
        "title": "title",
        "company_name": "company",
        "description": "description",
    },
}
_OVERLAY = {
    "version": 1,
    "type": "overlay",
    "extends": _HOST_BASENAME,
    "company_keys": ["feed.example.com/boards/acme"],
    "jmespath": {"company_name": "'Acme'"},
}
_DOCUMENT = {"title": "Engineer", "description": "Builds things."}
_SNAPSHOT = {
    "url": _URL,
    "title": "Engineer",
    "company_name": "Acme",
    "description": "Builds things.",
}


def _case(root: Path, basename: str, documents: dict[str, dict]):
    fixtures = root / "fixtures" / basename
    fixtures.mkdir(parents=True)
    (fixtures / "detail.json").write_text(json.dumps(_DOCUMENT))
    (fixtures / "expected.json").write_text(json.dumps(_SNAPSHOT))
    mappings = root / "mappings"
    mappings.mkdir()
    for name, document in documents.items():
        (mappings / f"{name}.json").write_text(json.dumps(document))

    class _Case(DetailMappingSnapshotTest, unittest.TestCase):
        def _fixtures_dir(self_inner) -> Path:
            return fixtures

        def _mapping_path(self_inner) -> Path:
            return mappings / f"{basename}.json"

    _Case.basename = basename
    return _Case


def _run(case) -> unittest.TestResult:
    return unittest.TestLoader().loadTestsFromTestCase(case).run(unittest.TestResult())


class TestDetailSnapshotUsesTheMergedMapping(unittest.TestCase):
    def _result(self, basename: str, documents: dict[str, dict]):
        with tempfile.TemporaryDirectory() as tmp:
            return _run(_case(Path(tmp), basename, documents))

    def test_host_mapping_passes_with_the_overlay_supplying_its_company(self):
        result = self._result(
            _HOST_BASENAME, {_HOST_BASENAME: _HOST, _OVERLAY_BASENAME: _OVERLAY}
        )
        self.assertTrue(result.wasSuccessful(), result.failures or result.errors)

    def test_overlay_passes_its_own_snapshot(self):
        result = self._result(
            _OVERLAY_BASENAME, {_HOST_BASENAME: _HOST, _OVERLAY_BASENAME: _OVERLAY}
        )
        self.assertTrue(result.wasSuccessful(), result.failures or result.errors)

    def test_host_mapping_alone_fails_when_it_states_no_company(self):
        result = self._result(_HOST_BASENAME, {_HOST_BASENAME: _HOST})
        self.assertFalse(result.wasSuccessful())

    def test_a_sibling_host_document_for_the_same_domain_is_not_evaluated(self):
        host = {**_HOST, "jmespath": {**_HOST["jmespath"], "company_name": "'Acme'"}}
        sibling = {**host, "jmespath": {**host["jmespath"], "title": "'Wrong'"}}
        result = self._result(
            _HOST_BASENAME, {_HOST_BASENAME: host, "zz_feed_detail_v2": sibling}
        )
        self.assertTrue(result.wasSuccessful(), result.failures or result.errors)


if __name__ == "__main__":
    unittest.main()
