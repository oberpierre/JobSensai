"""The mapping engine: interprets a parsing rule expressed as a JMESPath document.

A document declares `version` (must be 1), `type` (`index` or `detail`), a non-empty
`domains` list and a `jmespath` block of one expression string per key: `postings` and
`posting_url`, plus an optional `content_url`, for an index document, a subset of the
Silver schema for a detail one. The
declared `type` selects which of those two key vocabularies the block is checked
against, rather than the keys themselves selecting the type. Every expression is
compiled once at construction, so a typo in a document fails loudly there rather
than the first time a posting reaches it.
"""

import html
import json
import logging
import math
from pathlib import Path
from typing import Any
from urllib.parse import (
    SplitResult,
    parse_qsl,
    urlencode,
    urljoin,
    urlsplit,
    urlunsplit,
)

import jmespath
from jmespath import functions

from adapters.adapters._markdown import html_to_markdown
from adapters.adapters._pay import pay_period
from adapters.adapters.base import DetailMapping, IndexMapping, PostingRef

logger = logging.getLogger(__name__)

# The Silver schema jmespath keys a detail document may declare, matching what
# ExtractionAdapter.extract() returns.
_SILVER_SCHEMA_KEYS = frozenset(
    {
        "title",
        "company_name",
        "employment_type",
        "locations",
        "categories",
        "description",
        "metadata",
        "pay",
    }
)

# The jmespath keys an index document may declare, content_url being optional.
_INDEX_JMESPATH_KEYS = frozenset({"postings", "posting_url", "content_url"})
_INDEX_REQUIRED_KEYS = frozenset({"postings", "posting_url"})

_TOP_LEVEL_KEYS = frozenset({"version", "type", "domains", "jmespath", "pagination"})
_PAGINATION_KEYS = frozenset({"param", "offset", "step"})

_KIND_INDEX = "index"
_KIND_DETAIL = "detail"

_SUPPORTED_VERSION = 1


class MappingError(ValueError):
    """A mapping document failed construction-time validation."""


class _MappingFunctions(functions.Functions):
    """The custom JMESPath functions a mapping document may call.

    unescape and markdown are typed to a single string argument, so applying either
    to a list raises at map time rather than silently stringifying it.
    """

    def __init__(self, request_params: dict[str, str] | None = None) -> None:
        super().__init__()
        self._request_params = request_params or {}

    @functions.signature({"types": ["string"]})
    def _func_request_param(self, name: str) -> str | None:
        return self._request_params.get(name)

    @functions.signature({"types": ["string", "null"]})
    def _func_unescape(self, value: str | None) -> str | None:
        # An absent source key evaluates to None quietly, like any other path.
        # A genuine type mismatch (a list, say) is the loud case this signature guards.
        return html.unescape(value) if value is not None else None

    @functions.signature({"types": ["string", "null"]})
    def _func_markdown(self, value: str | None) -> str | None:
        return html_to_markdown(value) if value is not None else None

    @functions.signature({"types": []})
    def _func_hundredths(self, value: object) -> float | None:
        # A wrongly typed pay argument yields null rather than raising, because a
        # raise would refuse the whole posting.
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return value / 100
        return None

    @functions.signature({"types": []})
    def _func_pay_period(self, value: object) -> str | None:
        return pay_period(value) if isinstance(value, str) else None


_CUSTOM_FUNCTION_NAMES = frozenset(
    {"unescape", "markdown", "hundredths", "pay_period", "request_param"}
)
_BUILTIN_FUNCTION_NAMES = frozenset(functions.Functions.FUNCTION_TABLE.keys())
_KNOWN_FUNCTION_NAMES = _BUILTIN_FUNCTION_NAMES | _CUSTOM_FUNCTION_NAMES


def _options_for(url: str) -> jmespath.Options:
    """Options whose request_param() reads the query of *url*, last copy winning."""
    params = dict(parse_qsl(urlsplit(url).query, keep_blank_values=True))
    return jmespath.Options(custom_functions=_MappingFunctions(params))


def evaluate_expression(
    expression: str, document: dict | list, request_url: str
) -> Any:
    """Evaluate *expression* against *document*, outside any mapping document.

    The engine's one door for an ad-hoc expression a document never declared, a
    spider's ``filter.`` key today. Compiling then searching with
    explicit options, rather than the ``jmespath.search`` shortcut that defaults
    ``options`` to ``None``, keeps ``unescape``, ``markdown`` and the unknown-function
    walk below live for this caller too. ``request_param()`` reads *request_url*.
    """
    try:
        compiled = jmespath.compile(expression)
    except jmespath.exceptions.ParseError as exc:
        raise MappingError(
            f"invalid jmespath expression {expression!r}: {exc}"
        ) from exc
    except TypeError as exc:
        raise MappingError(f"jmespath expression must be a string: {exc}") from exc
    _validate_function_names(compiled.parsed)
    try:
        return compiled.search(document, options=_options_for(request_url))
    except jmespath.exceptions.JMESPathError as exc:
        raise MappingError(f"evaluating {expression!r} failed: {exc}") from exc


def _validate_function_names(node: Any) -> None:
    """Walk a compiled expression's parsed tree, refusing any unknown function call.

    ``jmespath.compile`` does not check function names on its own, those resolving
    only during evaluation, so an unknown name would otherwise surface at the first
    posting mapped rather than here.
    """
    if not isinstance(node, dict):
        return
    if node.get("type") == "function_expression":
        name = node.get("value")
        if name not in _KNOWN_FUNCTION_NAMES:
            raise MappingError(f"unknown function: {name!r}")
    for child in node.get("children", []):
        _validate_function_names(child)


def _validate_top_level(document: dict) -> None:
    unknown = set(document) - _TOP_LEVEL_KEYS
    if unknown:
        raise MappingError(f"unknown top-level key(s): {sorted(unknown)}")


def _validate_version(document: dict) -> None:
    if document.get("version") != _SUPPORTED_VERSION:
        raise MappingError(f"unsupported version: {document.get('version')!r}")


def _validate_type(document: dict, expected: str) -> None:
    # Checked by the class itself, not only by load_mapping, so constructing
    # MappedIndex/MappedDetail directly cannot get round the declaration.
    kind = document.get("type")
    if kind != expected:
        raise MappingError(f"expected type {expected!r}, found {kind!r}")


def _validate_domains(document: dict) -> list[str]:
    domains = document.get("domains")
    if (
        not isinstance(domains, list)
        or not domains
        or not all(isinstance(entry, str) for entry in domains)
    ):
        raise MappingError("'domains' must be a non-empty list of strings")
    return list(domains)


def _compile_jmespath_block(document: dict, allowed_keys: frozenset) -> dict:
    block = document.get("jmespath")
    if not isinstance(block, dict):
        raise MappingError("'jmespath' must be an object")
    if not block:
        raise MappingError("'jmespath' must not be empty")
    compiled = {}
    for key, expression in block.items():
        if key not in allowed_keys:
            raise MappingError(f"unknown jmespath key: {key!r}")
        try:
            parsed = jmespath.compile(expression)
        except jmespath.exceptions.ParseError as exc:
            raise MappingError(
                f"invalid jmespath expression for {key!r}: {exc}"
            ) from exc
        except TypeError as exc:
            raise MappingError(
                f"jmespath expression for {key!r} must be a string: {exc}"
            ) from exc
        _validate_function_names(parsed.parsed)
        compiled[key] = parsed
    return compiled


def _is_finite_number(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _compile_pagination(
    block: Any,
) -> tuple[str, jmespath.parser.ParsedResult, jmespath.parser.ParsedResult] | None:
    if block is None:
        return None
    if not isinstance(block, dict) or set(block) != _PAGINATION_KEYS:
        raise MappingError(
            f"'pagination' must be an object of exactly {sorted(_PAGINATION_KEYS)}"
        )
    param = block["param"]
    if not isinstance(param, str) or not param:
        raise MappingError("pagination 'param' must be a non-empty string")
    compiled = []
    for key in ("offset", "step"):
        try:
            parsed = jmespath.compile(block[key])
        except jmespath.exceptions.ParseError as exc:
            raise MappingError(f"invalid pagination {key!r} expression: {exc}") from exc
        except TypeError as exc:
            raise MappingError(f"pagination {key!r} must be a string: {exc}") from exc
        _validate_function_names(parsed.parsed)
        compiled.append(parsed)
    return param, compiled[0], compiled[1]


def _with_query_param(parts: SplitResult, param: str, value: str) -> str:
    """Rebuild the URL with one *param* pair set to *value*, others as written.

    The first copy keeps its own spelling of the name, so an encoded name stays
    encoded, and a name appended fresh is encoded by urlencode.
    """
    pairs: list[str] = []
    written = False
    for pair in parts.query.split("&"):
        if not pair:
            continue
        decoded = parse_qsl(pair, keep_blank_values=True)
        if not decoded or decoded[0][0] != param:
            pairs.append(pair)
        elif not written:
            raw_name = pair.split("=", 1)[0]
            pairs.append(f"{raw_name}={urlencode([('', value)])[1:]}")
            written = True
    if not written:
        pairs.append(urlencode([(param, value)]))
    return urlunsplit(parts._replace(query="&".join(pairs)))


class MappedIndex(IndexMapping):
    """An index mapping interpreted from a document: finds postings and their URLs."""

    def __init__(self, document: dict) -> None:
        _validate_top_level(document)
        _validate_version(document)
        _validate_type(document, _KIND_INDEX)
        self.domains: list[str] = _validate_domains(document)
        self._compiled = _compile_jmespath_block(document, _INDEX_JMESPATH_KEYS)
        missing = _INDEX_REQUIRED_KEYS - self._compiled.keys()
        if missing:
            raise MappingError(f"index document missing key(s): {sorted(missing)}")
        self._pagination = _compile_pagination(document.get("pagination"))

    def next_page_url(self, document: dict | list, request_url: str) -> str | None:
        if self._pagination is None:
            return None
        param, offset_expr, step_expr = self._pagination
        parts = urlsplit(request_url)
        options = _options_for(request_url)
        try:
            offset = offset_expr.search(document, options=options)
            step = step_expr.search(document, options=options)
        except jmespath.exceptions.JMESPathError as exc:
            logger.warning("Paging ended at %s: %s", request_url, exc)
            return None
        if not _is_finite_number(offset) or offset < 0:
            logger.warning(
                "Paging ended at %s: offset resolved to %r, not zero or more",
                request_url,
                offset,
            )
            return None
        if not _is_finite_number(step) or step <= 0:
            logger.warning(
                "Paging ended at %s: step resolved to %r, not a positive number",
                request_url,
                step,
            )
            return None
        advanced = offset + step
        if advanced == int(advanced):
            advanced = int(advanced)
        return _with_query_param(parts, param, str(advanced))

    def _resolve_url(
        self, key: str, element: Any, start_url: str, options: jmespath.Options
    ) -> str:
        """Evaluate the *key* expression on *element* into an absolute URL.

        Raises ValueError, naming the key, when it gives no usable address.
        """
        try:
            value = self._compiled[key].search(element, options=options)
        except jmespath.exceptions.JMESPathError as exc:
            raise ValueError(f"{key} expression raised: {exc}") from exc
        if not isinstance(value, str) or not value:
            raise ValueError(f"{key} resolved to {value!r}, not a non-empty string")
        try:
            return urljoin(start_url, value)
        except ValueError as exc:
            raise ValueError(
                f"{key} {value!r} did not resolve to a URL: {exc}"
            ) from exc

    def references(self, document: dict | list, start_url: str) -> list[PostingRef]:
        options = _options_for(start_url)
        try:
            postings = self._compiled["postings"].search(document, options=options)
        except jmespath.exceptions.JMESPathError as exc:
            logger.error("postings expression raised for %s: %s", start_url, exc)
            return []
        if not isinstance(postings, list):
            logger.error(
                "postings expression for %s resolved to %s, not a list",
                start_url,
                type(postings).__name__,
            )
            return []
        refs = []
        for element in postings:
            # One posting's surprise (a raise, or a shape a URL expression can't resolve
            # into an address) is never evidence about the rest of the response.
            try:
                resolved_url = self._resolve_url(
                    "posting_url", element, start_url, options
                )
            except ValueError as exc:
                logger.error("Skipping a posting from %s: %s", start_url, exc)
                continue
            try:
                content_url = (
                    self._resolve_url("content_url", element, start_url, options)
                    if "content_url" in self._compiled
                    else None
                )
            except ValueError as exc:
                logger.error(
                    "Skipping the posting %s from %s: %s", resolved_url, start_url, exc
                )
                continue
            posting_document = element if isinstance(element, (dict, list)) else None
            refs.append(
                PostingRef(
                    url=resolved_url,
                    document=posting_document,
                    content_url=content_url,
                )
            )
        return refs


class MappedDetail(DetailMapping):
    """A detail mapping interpreted from a document: reads a posting into Silver."""

    def __init__(self, document: dict) -> None:
        _validate_top_level(document)
        _validate_version(document)
        _validate_type(document, _KIND_DETAIL)
        if "pagination" in document:
            raise MappingError("a detail document cannot declare pagination")
        self.domains: list[str] = _validate_domains(document)
        self._compiled = _compile_jmespath_block(document, _SILVER_SCHEMA_KEYS)

    def to_silver(self, document: dict | list, source_url: str) -> dict:
        options = _options_for(source_url)
        return {
            key: expr.search(document, options=options)
            for key, expr in self._compiled.items()
        }


def load_mapping(document: dict) -> IndexMapping | DetailMapping:
    """Build the mapping *document* describes, dispatched on its own ``type``."""
    _validate_top_level(document)
    kind = document.get("type")
    if kind == _KIND_INDEX:
        return MappedIndex(document)
    if kind == _KIND_DETAIL:
        return MappedDetail(document)
    raise MappingError(f"unknown mapping type: {kind!r}")


def load_mapping_file(path: Path) -> IndexMapping | DetailMapping:
    """``json.load`` *path* and build the mapping it describes."""
    return load_mapping(json.loads(path.read_text()))
