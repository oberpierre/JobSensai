from urllib.parse import urljoin

from bs4 import BeautifulSoup

from adapters.adapters.base import DiscoveryAdapter


class JobsAppleComDiscoveryAdapter(DiscoveryAdapter):
    domains = ["jobs.apple.com"]

    def get_job_links(self, html: str, url: str) -> list[str]:
        try:
            soup = BeautifulSoup(html, "html.parser")
            seen = set()
            results = []
            for a in soup.find_all("a", attrs={"data-discover": "true"}):
                href = a.get("href")
                if not href:
                    continue
                resolved = urljoin(url, href)
                if (
                    "/en-us/details/" in resolved
                    and "/locationPicker" not in resolved
                    and resolved not in seen
                ):
                    seen.add(resolved)
                    results.append(resolved)
            return results
        except Exception:
            return []

    def get_next_page_links(self, html: str, url: str) -> list[str]:
        try:
            soup = BeautifulSoup(html, "html.parser")
            seen = set()
            results = []
            # Look for pagination links (e.g., "Next", page numbers, etc.)
            # In this page structure there are no pagination controls visible.
            # Check for common pagination patterns just in case.
            for a in soup.find_all("a", href=True):
                href = a.get("href", "")
                resolved = urljoin(url, href)
                # Pagination links typically contain page parameters or pagination paths
                if (
                    any(
                        marker in resolved.lower()
                        for marker in ["?page=", "/page/", "next-page", "next_page"]
                    )
                    and resolved not in seen
                ):
                    seen.add(resolved)
                    results.append(resolved)
            return results
        except Exception:
            return []
