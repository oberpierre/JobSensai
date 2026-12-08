from abc import ABC, abstractmethod
from dataclasses import dataclass


class DiscoveryAdapter(ABC):
    """Abstract base class for job discovery (finding links)."""

    # Declare the domains handled, e.g. ["example.com", "www.example.com"].
    domains: list[str] = []

    @abstractmethod
    def get_job_links(self, html: str, url: str) -> list[str]:
        """Extracts job posting URLs from a job board listing page.

        Args:
            html: The raw HTML content of the listing page.
            url: The URL of the listing page (for resolving relative links).

        Returns:
            A list of absolute URLs for job postings.
        """
        pass

    @abstractmethod
    def get_next_page_links(self, html: str, url: str) -> list[str]:
        """Extracts pagination URLs from a job board listing page.

        Args:
            html: The raw HTML content of the listing page.
            url: The URL of the listing page.

        Returns:
            A list of absolute URLs for the next pages.
        """
        pass

    @property
    def version(self) -> int:
        """Returns the version of this adapter."""
        return 1


@dataclass(frozen=True)
class PostingRef:
    """One posting the index stage found."""

    url: str  # canonical URL, and the posting's identity in Bronze
    # The posting in hand, or None. It is stored as is only when `content_url` is None.
    document: dict | list | None
    # Where the posting is fetched from when set, its document serving only filters.
    content_url: str | None = None


class IndexMapping(ABC):
    """Finds postings in an API response and the URL each one is identified by.

    Declares ``domains`` like DiscoveryAdapter/ExtractionAdapter for the Python escape
    hatch. A document-driven mapping (``adapters/adapters/mapping.py::MappedIndex``)
    carries its ``domains`` per instance instead.
    """

    domains: list[str] = []

    def next_page_url(self, document: dict | list, request_url: str) -> str | None:
        """Return the address of the page after *document*, or None for a single page.

        The spider decides whether to follow it, since only the crawl knows which
        postings it has already seen.
        """
        return None

    @abstractmethod
    def references(self, document: dict | list, start_url: str) -> list[PostingRef]:
        """Return the postings *document* (the response to *start_url*) carries."""
        pass


class DetailMapping(ABC):
    """Reads one posting document into the Silver schema."""

    domains: list[str] = []

    @abstractmethod
    def to_silver(self, document: dict | list, source_url: str) -> dict:
        """Return the Silver fields *document* (one posting) carries.

        *source_url* is the response the document was taken from, which an
        expression reads through ``request_param()``.
        """
        pass


class ExtractionAdapter(ABC):
    """Abstract base class for job data extraction."""

    # declares the domains handled, e.g. ["example.com", "www.example.com"].
    domains: list[str] = []

    # True when the posting is built in the browser, so the crawler must render it.
    rendered: bool = False

    @abstractmethod
    def extract(self, html: str, url: str) -> dict:
        """Extracts structured job data from a job detail page.

        Args:
            html: The raw HTML content of the job detail page.
            url: The URL of the job posting.

        Returns:
            A dictionary containing the extracted job data (Silver Schema).
        """
        pass

    @property
    def version(self) -> int:
        """Returns the version of this adapter."""
        return 1
