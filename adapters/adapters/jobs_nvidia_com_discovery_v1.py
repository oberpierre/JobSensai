from urllib.parse import urljoin

from bs4 import BeautifulSoup

from adapters.adapters.base import DiscoveryAdapter


class JobsNvidiaComDiscoveryAdapter(DiscoveryAdapter):
    domains = ["jobs.nvidia.com"]

    def get_job_links(self, html: str, url: str) -> list[str]:
        try:
            soup = BeautifulSoup(html, "html.parser")
            job_list = soup.find("div", attrs={"aria-label": "Job search results"})
            if not job_list:
                return []
            links = []
            for a in job_list.find_all("a", href=True):
                href = a["href"]
                if "/careers/job/" in href:
                    links.append(urljoin(url, href))
            return links
        except Exception:
            return []

    def get_next_page_links(self, html: str, url: str) -> list[str]:
        try:
            soup = BeautifulSoup(html, "html.parser")
            # No pagination controls present in this page structure
            return []
        except Exception:
            return []
