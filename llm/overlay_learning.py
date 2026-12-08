"""Learn a company's overlay of its host's detail mapping, test-first."""

import json

from adapters.adapters.mapping import MappingError, load_mapping
from llm import adapter_files
from llm.adapter_files import (
    _SILVER_FIELDS,
    MappingNames,
    _mapping_names,
    _write_mapping,
    _write_mapping_snapshot,
)
from llm.learning_errors import UnlearnablePage
from llm.mapping_learning import ground_detail
from llm.model import LLMModel, parse_json_object, strip_code_fences


def _same(grounded: object, resolved: object) -> bool:
    if isinstance(grounded, str) and isinstance(resolved, str):
        return grounded.strip() == resolved.strip()
    return grounded == resolved


def _load_host_mapping(extends: str, host: str) -> dict:
    path = adapter_files._ADAPTERS_DIR / "mappings" / f"{extends}.json"
    try:
        document = json.loads(path.read_text())
        load_mapping(document)
    except (OSError, ValueError, MappingError) as exc:
        raise UnlearnablePage(f"the host mapping {extends} is unusable: {exc}") from exc
    if document.get("type") != "detail" or host not in document.get("domains", []):
        raise UnlearnablePage(f"{extends} is not a detail mapping of {host}")
    return document


def learn_overlay(
    model: LLMModel, extends: str, company_key: str, url: str, document: dict | list
) -> tuple[MappingNames, str]:
    """Write the overlay for *company_key*, stating every field the host mapping
    reads differently from what the truth agent grounded on the posting.
    """
    names = _mapping_names(company_key, "overlay")
    host = _load_host_mapping(extends, company_key.split("/")[0])
    text, expected = ground_detail(model, url, document)
    try:
        host_result = load_mapping(host).to_silver(document, url)
    except MappingError as exc:
        raise UnlearnablePage(f"the host mapping failed on the posting: {exc}") from exc

    # A company the posting never states is still overridden, since a missing one
    # is what requested the overlay.
    fields = [
        field
        for field in _SILVER_FIELDS
        if (field in expected and not _same(expected[field], host_result.get(field)))
        or (field == "company_name" and not host_result.get(field))
    ]
    if not fields:
        raise UnlearnablePage("the host mapping already yields every grounded value")

    _write_mapping_snapshot(
        names, "detail.json", text, expected, "DetailMappingSnapshotTest"
    )
    reply = model.generate_overlay(host, host_result, expected, fields, url, text)
    parsed = parse_json_object(strip_code_fences(reply))
    if parsed == {}:
        # What the model produced, not what could be salvaged, as a host mapping does.
        _write_mapping(names, reply)
        return names, model.model_name
    _write_mapping(
        names,
        json.dumps(
            {
                **parsed,
                "version": 1,
                "type": "overlay",
                "extends": extends,
                "company_keys": [company_key],
            },
            indent=2,
        ),
    )
    return names, model.model_name
