from urllib.parse import parse_qs as urlparseqs
from urllib.parse import urlencode, urljoin, urlsplit, urlunsplit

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
            next_urls = soup.find("button", attrs={"aria-label": "Next jobs"})
            if next_urls and next_urls.attrs.get("aria-disabled") != "true":
                links = self.get_job_links(html, url)
                urlparts = urlsplit(url)
                qs = urlparseqs(qs=urlparts.query)
                start = int(qs["start"][0]) if "start" in qs else 0
                qs["start"] = [str(start + len(links))]
                return [
                    urlunsplit(
                        [
                            urlparts.scheme,
                            urlparts.netloc,
                            urlparts.path,
                            urlencode(qs, doseq=True),
                            urlparts.fragment,
                        ]
                    )
                ]
            return []
        except Exception:
            return []
