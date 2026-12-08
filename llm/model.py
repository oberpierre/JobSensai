import json
import logging
import os
from pathlib import Path
from string import Template

from langchain_ollama import OllamaLLM

logger = logging.getLogger(__name__)


def strip_code_fences(text: str) -> str:
    """Drop a leading/trailing markdown code fence if the model wrapped its output."""
    lines = text.strip().splitlines()
    if lines and lines[0].startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].startswith("```"):
        lines = lines[:-1]
    return "\n".join(lines).strip() + "\n"


def parse_json_object(raw: str) -> dict:
    """Parse an LLM JSON reply into a dict, tolerating stray prose or code fences."""
    candidates = [raw]
    start, end = raw.find("{"), raw.rfind("}")
    if start != -1 and end != -1:
        candidates.append(raw[start : end + 1])
    for candidate in candidates:
        try:
            result = json.loads(candidate)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(result, dict):
            return result
    return {}


# How much cleaned HTML to put in a prompt. The old 8k cap dropped everything on real
# pages: a listing's job links can start ~70k chars in — so the model saw only the
# header/nav. Keep within the model's context window (see OLLAMA_NUM_CTX).
def html_char_budget() -> int:
    # Read per call, not at import: every caller imports this module before its own
    # load_dotenv() runs, so an import-time read never sees a .env value.
    return int(os.getenv("LLM_HTML_CHARS", "120000"))


# Ollama sizes its KV cache from num_ctx, so the window is set per adapter type.
# Discovery feeds a pruned link-only skeleton that stays small. Detail pages carry the
# full posting body (a 1 MB page cleans to ~120k chars) and need a wider window, else
# Ollama truncates the tail holding the content. Overridable per box for tuning.
# Read per call for the same reason the budget above is.
def discovery_num_ctx() -> int:
    return int(os.getenv("DISCOVERY_NUM_CTX", "32768"))


def extraction_num_ctx() -> int:
    return int(os.getenv("EXTRACTION_NUM_CTX", "65536"))


def index_num_ctx() -> int:
    return int(os.getenv("INDEX_NUM_CTX", "65536"))


_PROMPT_DIR = Path(__file__).parent / "prompts"
_TEMPLATE_CACHE: dict[str, str] = {}


def _load_template(name: str) -> str:
    if name not in _TEMPLATE_CACHE:
        _TEMPLATE_CACHE[name] = (_PROMPT_DIR / name).read_text()
    return _TEMPLATE_CACHE[name]


# Injected verbatim into the extraction prompts (kept brace-free so str.format leaves it
# untouched). Discovery adapters get an empty schema section.
_SILVER_SCHEMA = (
    "\nThe extract() dict must match this Silver schema (all keys required):\n"
    "    title: str, company_name: str, employment_type: str | None,\n"
    "    locations: list[str], categories: list[str],\n"
    "    description: str (as markdown), metadata: dict, pay: dict | None\n"
)

# Defines the Silver fields whose types alone do not say what belongs in them. Like
# _SILVER_SCHEMA it stays free of braces and `$`, so no template engine disturbs it.
_SILVER_FIELD_DEFINITIONS = (
    "- categories: the department, team or job-category names the posting states, "
    "such as Engineering or Customer Success. Never a location, an employment type, "
    "a seniority level or a skill.\n"
    "- metadata: an object of the facts the posting states that a job seeker would "
    "weigh and no other field holds, such as a remote, hybrid or on-site "
    "arrangement, a seniority or experience level, or an application deadline. Name "
    "each key in lower snake_case English after the fact it holds. It never holds an "
    "identifier, a requisition number, a URL, the board's own publish or update "
    "timestamps, a language code, privacy, consent, compliance or AI-disclosure "
    "settings, or a value another field already holds.\n"
    "- pay: the pay range the posting states, as an object with exactly the keys "
    "min, max, currency and period, or null when the posting states no amounts. min "
    "and max are numbers in the currency's major unit, so a salary of 190,000 "
    "dollars is 190000 and never 19000000 cents. A single stated amount goes in "
    "both min and max. A bound is null only when the posting states just one end, "
    "as in from 50,000 or up to 80,000. Never invent a bound. currency is the ISO "
    "4217 code in capitals, such as USD or EUR. period is one of year, month, week, "
    "day or hour. When the posting states several ranges, use the first. Pay never "
    "goes in metadata.\n"
)

_ROLE = {
    "discovery": {
        "base_class": "DiscoveryAdapter",
        "requirements": (
            "Implement get_job_links(html, url) -> list[str] returning ONLY the URLs "
            "of individual job-detail postings, and get_next_page_links(html, url) -> "
            "list[str] returning ONLY pagination / next-page URLs. Both are absolute. "
            "Never put a pagination link in the job links, nor a job link in it."
        ),
        "schema": "",
        "test_contract": (
            "Your output is compared by **exact set** against a snapshot of this page: "
            "returning any extra item (e.g. a pagination link among the job links) or "
            "missing one **fails**. Be precise about which elements you select."
        ),
    },
    "extraction": {
        "base_class": "ExtractionAdapter",
        "requirements": (
            "Implement extract(html, url) -> dict matching the Silver schema below. "
            "For description, find the single element holding the posting body, remove "
            "any child nodes that are not part of it (apply widgets, share bars, "
            "related-jobs), and convert it with the shared helper — never hand-roll "
            "markdown: `from adapters.adapters._markdown import html_to_markdown`, "
            "then `description = html_to_markdown(node)`."
        ),
        "schema": (
            _SILVER_SCHEMA
            + "Where a field's type does not say what belongs in it, the field means "
            "exactly this:\n" + _SILVER_FIELD_DEFINITIONS
        ),
        "test_contract": (
            "Your output dict is compared field-by-field against a snapshot of this "
            "page. title, company_name and description are required; title and "
            "company_name must match exactly; description must equal the markdown that "
            "html_to_markdown produces for the body you select, so use that helper and "
            "pick the right node; locations and categories are compared as sets; "
            "employment_type and metadata are optional. The pay object is compared "
            "exactly when the snapshot states it. Extract what the page states — "
            "do not summarise or invent."
        ),
    },
}


# What the truth agent must enumerate per adapter type. Kept as a `$`-template (not
# str.format) because the output shapes contain literal JSON braces.
_EXPECTED = {
    "discovery": {
        "instructions": (
            "List every job-detail link and every next-page (pagination) link on this "
            "listing page."
        ),
        "output_shape": (
            '{"job_links": ["<absolute url>", ...], '
            '"next_page_links": ["<absolute url>", ...]}'
        ),
    },
    "extraction": {
        "instructions": (
            "Extract the job posting's fields into the Silver schema. Render "
            "description as markdown (headings with #, lists as - or 1., paragraphs "
            "preserved), with the top heading starting at level 1 (#). Omit a "
            "metadata key whose value the page leaves null or empty. Where a "
            "field's type does not say what belongs in it, the field means exactly "
            "this:\n\n" + _SILVER_FIELD_DEFINITIONS
        ),
        "output_shape": (
            '{"title": "...", "company_name": "...", '
            '"employment_type": "... or null", "locations": ["..."], '
            '"categories": ["..."], "description": "...", "metadata": {}, '
            '"pay": {"min": <number or null>, "max": <number or null>, '
            '"currency": "...", "period": "..."} or null}'
        ),
    },
}


def build_expected_prompt(adapter_type: str, cleaned_html: str, url: str) -> str:
    """Render the truth-agent prompt asking for a grounded expected.json.

    ``cleaned_html`` is substituted verbatim, so sizing it is the caller's job.
    """
    role = _EXPECTED[adapter_type]
    template = Template(_load_template("expected_agent.md"))
    return template.safe_substitute(
        adapter_type=adapter_type,
        role_instructions=role["instructions"],
        output_shape=role["output_shape"],
        url=url,
        cleaned_html=cleaned_html,
    )


def build_code_prompt(
    adapter_type: str,
    cleaned_html: str,
    adapter_class: str,
    domains: list[str],
    base_code: str,
) -> str:
    """Render the code-agent prompt.

    The code agent never sees ``expected.json`` — only the base class and the HTML — so
    it must parse rather than hardcode. ``cleaned_html`` is substituted verbatim, so
    sizing it is the caller's job.
    """
    role = _ROLE[adapter_type]
    return Template(_load_template("code_agent.md")).safe_substitute(
        adapter_type=adapter_type,
        adapter_class=adapter_class,
        base_class=role["base_class"],
        role_requirements=role["requirements"],
        silver_schema=role["schema"],
        test_contract=role["test_contract"],
        domains=list(domains),
        base_code=base_code,
        cleaned_html=cleaned_html,
    )


_MAPPING_EXPECTED_TEMPLATES = {
    "index": "mapping_expected_agent.md",
    "detail": "mapping_detail_expected_agent.md",
}

_MAPPING_CODE_TEMPLATES = {
    "index": "mapping_code_agent.md",
    "detail": "mapping_detail_code_agent.md",
}


_TRIM_NOTICE = (
    "**This response was cut to fit.** Postings were dropped from its end, so it "
    "shows fewer postings than the board returned."
)


def _trim_notice(trimmed: bool, untrimmed_count: int | None) -> str:
    if not trimmed:
        return ""
    if untrimmed_count is None:
        return _TRIM_NOTICE
    return f"{_TRIM_NOTICE} The board returned {untrimmed_count} postings in all."


def build_mapping_expected_prompt(
    mapping_type: str,
    body: str,
    url: str,
    trimmed: bool = False,
    untrimmed_count: int | None = None,
) -> str:
    """Render the mapping truth-agent prompt asking for a grounded expected.json.

    Neither mapping template reuses ``expected_agent.md``: that one ends under a
    "Cleaned page HTML" heading, which would hand a JSON response to the agent
    under a heading calling it HTML. The detail template's markdown-transcription
    wording is copied from ``_EXPECTED["extraction"]`` on purpose, so the HTML and
    API detail paths agree on one description convention. ``body`` is substituted
    verbatim, so sizing it is the caller's job.
    """
    if mapping_type not in _MAPPING_EXPECTED_TEMPLATES:
        raise ValueError(f"unknown mapping type: {mapping_type!r}")
    template = Template(_load_template(_MAPPING_EXPECTED_TEMPLATES[mapping_type]))
    return template.safe_substitute(
        mapping_type=mapping_type,
        url=url,
        body=body,
        trim_notice=_trim_notice(trimmed, untrimmed_count),
        silver_field_definitions=_SILVER_FIELD_DEFINITIONS,
    )


def build_mapping_code_prompt(
    mapping_type: str,
    body: str,
    domains: list[str],
    url: str,
    trimmed: bool = False,
    untrimmed_count: int | None = None,
) -> str:
    """Render the mapping code-agent prompt asking for a ``jmespath`` block.

    ``body`` is substituted verbatim, so sizing it is the caller's job.
    """
    if mapping_type not in _MAPPING_CODE_TEMPLATES:
        raise ValueError(f"unknown mapping type: {mapping_type!r}")
    template = Template(_load_template(_MAPPING_CODE_TEMPLATES[mapping_type]))
    return template.safe_substitute(
        mapping_type=mapping_type,
        domains=list(domains),
        url=url,
        body=body,
        trim_notice=_trim_notice(trimmed, untrimmed_count),
        silver_field_definitions=_SILVER_FIELD_DEFINITIONS,
    )


def build_overlay_code_prompt(
    host_mapping: dict,
    host_result: dict,
    grounded: dict,
    fields: list[str],
    url: str,
    body: str,
) -> str:
    """Render the overlay code-agent prompt, which names the fields to override."""
    template = Template(_load_template("mapping_overlay_code_agent.md"))
    return template.safe_substitute(
        host_mapping=json.dumps(host_mapping["jmespath"], indent=2),
        host_result=json.dumps(host_result, indent=2, default=str),
        grounded=json.dumps(grounded, indent=2),
        fields=", ".join(fields),
        url=url,
        body=body,
        silver_field_definitions=_SILVER_FIELD_DEFINITIONS,
    )


class LLMModel:
    def __init__(
        self,
        model_name: str | None = None,
        base_url: str | None = None,
        num_ctx: int | None = None,
        temperature: float = 0.0,
        **kwargs,
    ):
        if model_name is None:
            model_name = os.getenv("OLLAMA_MODEL", "qwen3-coder:30b")
        self.model_name = model_name
        if base_url is None:
            base_url = "http://localhost:11434"
        if num_ctx is None:
            # Ollama otherwise defaults to a ~2-4k token window that silently truncates
            # large pages regardless of the model's real capacity.
            num_ctx = int(os.getenv("OLLAMA_NUM_CTX", "32768"))
        logger.info("Initializing Ollama with model: %s", model_name)
        logger.info(
            "Connecting to Ollama at %s (num_ctx=%d, temperature=%s)",
            base_url,
            num_ctx,
            temperature,
        )
        self.llm = OllamaLLM(
            model=self.model_name,
            base_url=base_url,
            num_ctx=num_ctx,
            temperature=temperature,
            **kwargs,
        )

    def generate_response(self, prompt: str) -> str:
        return self.llm.invoke(prompt)

    def generate_expected(self, adapter_type: str, cleaned_html: str, url: str) -> str:
        """Generate the grounded snapshot (expected.json body) for a page."""
        return self.generate_response(
            build_expected_prompt(adapter_type, cleaned_html, url)
        )

    def generate_code(
        self,
        adapter_type: str,
        cleaned_html: str,
        adapter_class: str,
        domains: list[str],
        base_code: str,
    ) -> str:
        """Generate the adapter implementation for *adapter_class*."""
        return self.generate_response(
            build_code_prompt(
                adapter_type, cleaned_html, adapter_class, domains, base_code
            )
        )

    def generate_mapping_expected(
        self,
        mapping_type: str,
        body: str,
        url: str,
        trimmed: bool = False,
        untrimmed_count: int | None = None,
    ) -> str:
        """Generate the grounded snapshot (expected.json body) for a mapping."""
        return self.generate_response(
            build_mapping_expected_prompt(
                mapping_type, body, url, trimmed, untrimmed_count
            )
        )

    def generate_mapping(
        self,
        mapping_type: str,
        body: str,
        domains: list[str],
        url: str,
        trimmed: bool = False,
        untrimmed_count: int | None = None,
    ) -> str:
        """Generate the mapping document's ``jmespath`` block."""
        return self.generate_response(
            build_mapping_code_prompt(
                mapping_type, body, domains, url, trimmed, untrimmed_count
            )
        )

    def generate_overlay(
        self,
        host_mapping: dict,
        host_result: dict,
        grounded: dict,
        fields: list[str],
        url: str,
        body: str,
    ) -> str:
        """Generate the overlay document's ``jmespath`` block."""
        return self.generate_response(
            build_overlay_code_prompt(
                host_mapping, host_result, grounded, fields, url, body
            )
        )
