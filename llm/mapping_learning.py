"""Learn an index or detail mapping from an API response, test-first, like an adapter.

The document is data rather than code, so the two agents here write a JMESPath
`jmespath` block instead of Python: a truth agent grounds what the response or
posting states, then a code agent writes the expression that finds it.
"""

import copy
import html
import json
import logging
from urllib.parse import parse_qsl, urlsplit

import jmespath

from adapters.adapters._markdown import html_to_markdown
from adapters.adapters.mapping import MappingError, evaluate_expression
from llm import adapter_files
from llm.adapter_files import (
    _SILVER_FIELDS,
    MappingNames,
    _is_grounded_text,
    _mapping_names,
    _write_mapping,
    _write_mapping_snapshot,
)
from llm.learning_errors import TruthAgentUnreadable, UnlearnablePage
from llm.model import (
    LLMModel,
    extraction_num_ctx,
    index_num_ctx,
    parse_json_object,
    strip_code_fences,
)

logger = logging.getLogger(__name__)

# Tokens reserved for the prompt scaffold around the body and the model's reply,
# subtracted from the context window before sizing the body to it.
_PROMPT_RESERVE_TOKENS = 4096

# JSON is denser per token than prose, so this deliberately underestimates rather
# than risk cutting a prompt mid-token.
_JSON_CHARS_PER_TOKEN = 2


def budget_chars(mapping_type: str) -> int:
    """The character budget a mapping body must fit, sized to its stage's window.

    The only place this arithmetic is written: `process_task` checks it is
    positive before taking a lease, and `learn_mapping` sizes or trims to it. Two
    copies would let the check guard a budget nothing reads.
    """
    if mapping_type == "index":
        window = index_num_ctx()
    elif mapping_type == "detail":
        window = extraction_num_ctx()
    else:
        raise ValueError(
            f"budget_chars supports mapping_type 'index' or 'detail', got "
            f"{mapping_type!r}"
        )
    window -= _PROMPT_RESERVE_TOKENS
    return window * _JSON_CHARS_PER_TOKEN


def _find_largest_array(node: object) -> list | None:
    """Return the array with the most elements anywhere in *node*, by reference.

    A reference into the (already copied) document, not a copy of it, so the
    caller's `.pop()` mutates the tree it walked rather than a throwaway.
    """
    best = node if isinstance(node, list) else None
    if isinstance(node, dict):
        children = node.values()
    elif isinstance(node, list):
        children = node
    else:
        children = ()
    for child in children:
        candidate = _find_largest_array(child)
        if candidate is not None and (best is None or len(candidate) > len(best)):
            best = candidate
    return best


def _trim_to_budget(document: dict | list, budget: int) -> tuple[dict | list, str]:
    """Drop array elements until the serialisation fits *budget*.

    Repeatedly drops the last element of the array with the most elements,
    wherever it sits, with no eligibility rule and no floor: on any real feed the
    postings array is the longest by a wide margin. The refusal is evaluated
    before each drop, which is what stops an all-singleton document from
    emptying its arrays and then indexing an empty list.
    """
    trimmed = copy.deepcopy(document)
    text = json.dumps(trimmed, indent=2)
    while len(text) > budget:
        array = _find_largest_array(trimmed)
        if array is None or len(array) <= 1:
            raise UnlearnablePage(
                f"response is {len(text)} chars, over the {budget}-char budget, and "
                "no array in it has more than one element left to drop"
            )
        array.pop()
        text = json.dumps(trimmed, indent=2)
    return trimmed, text


def _write_generated_mapping_document(
    names: MappingNames,
    model: LLMModel,
    mapping_type: str,
    domain: str,
    url: str,
    text: str,
    trimmed: bool = False,
    untrimmed_count: int | None = None,
) -> None:
    """Ask the code agent for the `jmespath` block and write the finished document.

    Shared by the index and detail flows: both let the orchestrator overwrite
    version/type/domains rather than trust what the model returned for them, since
    an invented hostname would otherwise produce a document that routes nothing.
    """
    code_reply = model.generate_mapping(
        mapping_type, text, [domain], url, trimmed, untrimmed_count=untrimmed_count
    )
    parsed_code = parse_json_object(strip_code_fences(code_reply))
    if parsed_code == {}:
        # A reviewer's question is what the model produced, not what could be
        # salvaged from it, so the unreadable reply is written verbatim.
        _write_mapping(names, code_reply)
        return
    document_out = {
        **parsed_code,
        "version": 1,
        "type": mapping_type,
        "domains": [domain],
    }
    _write_mapping(names, json.dumps(document_out, indent=2))


def _is_stated(value: object, kind: type, field: str, names: MappingNames) -> bool:
    """Whether the truth agent stated *field*, warning when it stated it malformed."""
    if value is None or value == kind():
        return False
    if isinstance(value, kind):
        return True
    logger.warning(
        "Dropped %s from the truth agent for %s: expected %s, got %r",
        field,
        names.basename,
        kind.__name__,
        value,
    )
    return False


def _content_urls_problem(content_urls: dict, job_links: list) -> str | None:
    """Name the first entry that is not a job link mapped to a non-empty string."""
    for key, value in content_urls.items():
        if key not in job_links:
            return f"{key!r} is not one of the job links"
        if not isinstance(value, str) or not value:
            return f"the content URL of {key!r} is {value!r}"
    return None


def _has_key(node: object, key: str) -> bool:
    if isinstance(node, dict):
        return key in node or any(_has_key(child, key) for child in node.values())
    if isinstance(node, list):
        return any(_has_key(child, key) for child in node)
    return False


def _paging_signal_exists(evidence: str, document: dict | list, url: str) -> bool:
    """Whether the cited signal is a request URL parameter or a key of the response.

    Checked against the untrimmed response, because trimming drops array elements
    and never the keys a cursor or total sits under.
    """
    if evidence in {name for name, _ in parse_qsl(urlsplit(url).query, True)}:
        return True
    key = evidence.split(".")[-1].replace("[]", "").strip("'\"` ")
    return bool(key) and _has_key(document, key)


def _learn_index_mapping(
    model: LLMModel, domain: str, url: str, document: dict | list
) -> tuple[MappingNames, str]:
    names = _mapping_names(domain, "index")
    _trimmed, trimmed_text = _trim_to_budget(document, budget_chars("index"))
    was_trimmed = trimmed_text != json.dumps(document, indent=2)
    postings = _find_largest_array(document)
    untrimmed_count = len(postings) if postings is not None else None

    truth = parse_json_object(
        model.generate_mapping_expected(
            "index", trimmed_text, url, was_trimmed, untrimmed_count=untrimmed_count
        )
    )
    if truth == {}:
        raise TruthAgentUnreadable("truth agent reply could not be parsed")
    job_links = truth.get("job_links", [])
    if not job_links:
        raise UnlearnablePage("truth agent grounded no job links")
    # Required by IndexMappingSnapshotTest as the urljoin base a relative
    # posting address resolves against.
    expected = {"url": url, "job_links": job_links}
    content_urls = truth.get("content_urls")
    if _is_stated(content_urls, dict, "content_urls", names):
        problem = _content_urls_problem(content_urls, job_links)
        if problem is None:
            expected["content_urls"] = content_urls
        else:
            logger.warning(
                "Dropped content_urls from the truth agent for %s: %s",
                names.basename,
                problem,
            )
    next_page_url = truth.get("next_page_url")
    evidence = truth.get("next_page_evidence")
    if _is_stated(next_page_url, str, "next_page_url", names):
        if _is_stated(
            evidence, str, "next_page_evidence", names
        ) and _paging_signal_exists(evidence, document, url):
            expected["next_page_url"] = next_page_url
            expected["next_page_evidence"] = evidence
        else:
            logger.warning(
                "Dropped next_page_url from the truth agent for %s: no paging "
                "signal %r in the response or request URL",
                names.basename,
                evidence,
            )
    _write_mapping_snapshot(
        names, "index.json", trimmed_text, expected, "IndexMappingSnapshotTest"
    )
    _write_generated_mapping_document(
        names, model, "index", domain, url, trimmed_text, was_trimmed, untrimmed_count
    )
    return names, model.model_name


def _calls_markdown_or_unescape(node: object) -> bool:
    """Walk a compiled expression's parsed tree for a `markdown` or `unescape` call.

    Such a source already converts, so the orchestrator rendering it again would
    convert the result a second time.
    """
    if not isinstance(node, dict):
        return False
    if node.get("type") == "function_expression" and node.get("value") in (
        "markdown",
        "unescape",
    ):
        return True
    return any(_calls_markdown_or_unescape(child) for child in node.get("children", []))


def _resolve_detail_description(
    truth: dict, document: dict | list, url: str
) -> tuple[str | None, dict | None]:
    """Resolve a detail truth reply's description: a named field, rendered once, or
    a transcription. Returns the description and the source to pin in
    expected.json, the latter None when the reply transcribed instead.
    """
    source = truth.get("description_source")
    if source is None:
        return truth.get("description"), None

    if not isinstance(source, dict):
        raise UnlearnablePage("description_source is not an object")
    field = source.get("field")
    if not isinstance(field, str):
        raise UnlearnablePage("description_source.field is not a string")
    html_escaped = source.get("html_escaped")
    if not isinstance(html_escaped, bool):
        raise UnlearnablePage("description_source.html_escaped is not a boolean")
    try:
        compiled = jmespath.compile(field)
    except jmespath.exceptions.JMESPathError as exc:
        raise UnlearnablePage(
            f"description_source.field does not compile: {exc}"
        ) from exc
    if _calls_markdown_or_unescape(compiled.parsed):
        raise UnlearnablePage(
            "description_source.field calls markdown or unescape, which would "
            "convert its result a second time"
        )
    try:
        value = evaluate_expression(field, document, url)
    except MappingError as exc:
        raise UnlearnablePage(
            f"description_source.field failed to evaluate: {exc}"
        ) from exc
    if not isinstance(value, str) or not value.strip():
        raise UnlearnablePage(
            "description_source.field did not select a non-blank string"
        )

    rendered = html.unescape(value) if html_escaped else value
    return html_to_markdown(rendered), source


def ground_detail(model: LLMModel, url: str, document: dict | list) -> tuple[str, dict]:
    """The posting's text and the `expected.json` its truth agent grounded.

    Shared by a host mapping and an overlay, which differ only in what the code
    agent is then asked to write against it.
    """
    text = json.dumps(document, indent=2)
    budget = budget_chars("detail")
    if len(text) > budget:
        # A detail document is never trimmed: its arrays are one posting's own
        # shape, not padding a trimmer could safely drop.
        raise UnlearnablePage(
            f"posting is {len(text)} chars, over the {budget}-char budget"
        )

    truth = parse_json_object(model.generate_mapping_expected("detail", text, url))
    if truth == {}:
        raise TruthAgentUnreadable("truth agent reply could not be parsed")

    description, description_source = _resolve_detail_description(truth, document, url)
    if not _is_grounded_text(truth.get("title")) or not _is_grounded_text(description):
        raise UnlearnablePage("truth agent grounded no title or description")

    expected = {
        "url": url,
        **{
            field: truth[field]
            for field in _SILVER_FIELDS
            if field != "description" and field in truth
        },
    }
    if not _is_grounded_text(expected.get("company_name")):
        # Left out rather than pinned blank: a mapping inferring a literal still
        # passes, and one with no company fails the required-field check.
        expected.pop("company_name", None)
    expected["description"] = description
    if description_source is not None:
        expected["description_source"] = description_source
    return text, expected


def _learn_detail_mapping(
    model: LLMModel, domain: str, url: str, document: dict | list
) -> tuple[MappingNames, str]:
    names = _mapping_names(domain, "detail")
    text, expected = ground_detail(model, url, document)
    _write_mapping_snapshot(
        names, "detail.json", text, expected, "DetailMappingSnapshotTest"
    )
    _write_generated_mapping_document(names, model, "detail", domain, url, text)
    return names, model.model_name


def company_note(names: MappingNames) -> str:
    """What a reviewer must check about the written detail mapping's company.

    Empty when the mapping reads the company from the posting, which needs no
    review beyond the snapshot. Judged from the mapping together with what the truth
    agent grounded, so it never claims the posting states no company on the mapping
    alone.
    """
    try:
        expression = json.loads(adapter_files._mapping_path(names).read_text())[
            "jmespath"
        ].get("company_name")
        expected = json.loads(
            (
                adapter_files._ADAPTERS_DIR
                / "fixtures"
                / names.basename
                / "expected.json"
            ).read_text()
        )
        grounded = expected.get("company_name")
        node = None
        if isinstance(expression, str) and expression.strip():
            node = jmespath.compile(expression).parsed
            document = json.loads(
                (
                    adapter_files._ADAPTERS_DIR
                    / "fixtures"
                    / names.basename
                    / "detail.json"
                ).read_text()
            )
            resolved = evaluate_expression(
                expression, document, expected.get("url", "")
            )
            # A path matching nothing leaves the company out as surely as no key.
            if not isinstance(resolved, str) or not resolved.strip():
                node = None
    except (OSError, ValueError, KeyError, AttributeError, MappingError) as exc:
        logger.error("Could not check the company of %s: %s", names.basename, exc)
        return (
            "The mapping's company could not be checked, so verify by hand that it "
            f"names the employer ({exc})."
        )
    if node is None and grounded:
        return (
            f"The truth agent grounded the company `{grounded}` but the mapping has "
            "none that resolves, so its snapshot fails. Add the company to the mapping."
        )
    if node is None:
        return (
            "Neither agent found a company, so the mapping has none that resolves "
            "and its snapshot fails. Add the company to the mapping and to "
            "`expected.json` before merging."
        )
    if node.get("type") != "literal":
        return ""
    return (
        f"The mapping states the company as the literal `{node['value']}` rather than "
        "reading it from the posting. Check it names the employer before merging."
    )


def content_url_note(names: MappingNames) -> str:
    """What a reviewer must check about the content URLs the truth agent stated.

    A content URL counts as read from the response only when its absolute form, or
    its path and query, appears verbatim in the fixture the agents saw. Any other
    was built from a template and an id, which two agents can guess identically
    wrong while the snapshot stays green.
    """
    fixtures = adapter_files._ADAPTERS_DIR / "fixtures" / names.basename
    try:
        content_urls = json.loads((fixtures / "expected.json").read_text()).get(
            "content_urls"
        )
        if not content_urls:
            return ""
        body = (fixtures / "index.json").read_text()
    except (OSError, ValueError, AttributeError) as exc:
        logger.error("Could not check the content URLs of %s: %s", names.basename, exc)
        return (
            "The mapping's content URLs could not be checked, so verify by hand "
            f"that they address each posting's content ({exc})."
        )
    inferred = []
    for content_url in content_urls.values():
        parts = urlsplit(content_url)
        path_and_query = parts.path + (f"?{parts.query}" if parts.query else "")
        if content_url not in body and not (path_and_query and path_and_query in body):
            inferred.append(content_url)
    if not inferred:
        return ""
    listed = ", ".join(f"`{url}`" for url in inferred)
    return (
        f"The truth agent inferred the content URLs {listed} rather than reading "
        "them from the response. Check each addresses the posting's content before "
        "merging."
    )


def paging_note(names: MappingNames) -> str:
    """What a reviewer is told about the next page an index mapping was pinned to."""
    try:
        expected = json.loads(
            (
                adapter_files._ADAPTERS_DIR
                / "fixtures"
                / names.basename
                / "expected.json"
            ).read_text()
        )
    except (OSError, ValueError) as exc:
        logger.error("Could not check the paging of %s: %s", names.basename, exc)
        return f"The paging could not be checked, so verify it by hand ({exc})."
    evidence = (
        expected.get("next_page_evidence") if isinstance(expected, dict) else None
    )
    if isinstance(evidence, str) and evidence:
        return f"Paging evidence: `{evidence}`, found in the response or request URL."
    return "Paging evidence: none: first page only."


def learn_mapping(
    model: LLMModel, domain: str, url: str, document: dict | list, mapping_type: str
) -> tuple[MappingNames, str]:
    """Generate a mapping for an API response or posting, test-first.

    Takes an already-parsed *document*, never a raw string: parsing and
    validating the body is `process_task`'s, before the lease.
    """
    if mapping_type == "index":
        return _learn_index_mapping(model, domain, url, document)
    if mapping_type == "detail":
        return _learn_detail_mapping(model, domain, url, document)
    raise ValueError(
        f"learn_mapping supports mapping_type 'index' or 'detail', got {mapping_type!r}"
    )
