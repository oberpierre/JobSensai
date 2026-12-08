import json

from bs4 import BeautifulSoup

from adapters.adapters._markdown import html_to_markdown
from adapters.adapters.base import ExtractionAdapter


class JobsNvidiaComExtractionAdapter(ExtractionAdapter):
    rendered = True
    domains = ["jobs.nvidia.com"]

    def extract(self, html: str, url: str) -> dict:
        soup = BeautifulSoup(html, "html.parser")

        # --- Title ---
        title = ""
        title_el = soup.find("h2", class_="position-title-3TPtN")
        if title_el:
            title = title_el.get_text(strip=True)

        # --- Company name ---
        company_name = ""
        navbar_code = soup.find("code", id="navbar-data")
        if navbar_code:
            try:
                navbar_data = json.loads(navbar_code.get_text())
                for item in (
                    navbar_data.get("navbarData", {})
                    .get("desktop", {})
                    .get("nav_left_items", [])
                ):
                    if item.get("type") == "BRANDING":
                        company_name = item.get("company_name", "")
                        break
            except (json.JSONDecodeError, KeyError, TypeError):
                pass

        # --- Employment type (Time Type) ---
        employment_type = None
        detail_list = soup.find("dl", class_="detailList-24k6P")
        if detail_list:
            for dt in detail_list.find_all("dt"):
                if dt.get_text(strip=True).lower() == "time type":
                    dd = dt.find_next_sibling("dd")
                    if dd:
                        employment_type = dd.get_text(strip=True) or None
                    break

        # --- Locations ---
        locations = []
        location_el = soup.find("div", class_="position-location-12ZUO")
        if location_el:
            loc_text = location_el.get_text(strip=True)
            if loc_text:
                locations.append(loc_text)

        # --- Categories ---
        categories = []

        # --- Description ---
        description = ""
        desc_container = soup.find("div", id="job-description-container")
        if desc_container:
            desc_node = desc_container.find("div", class_="container-3Gm1a")
            if desc_node:
                # Remove any non-content children (apply widgets, share bars, related-jobs)
                for child in desc_node.find_all(
                    lambda tag: tag.get("id")
                    in ("apply-widget", "share-bar", "related-jobs")
                    or (
                        tag.get("class")
                        and any(
                            c in (tag.get("class") or [])
                            for c in (
                                "applyWidget",
                                "shareBar",
                                "relatedJobs",
                                "similarJobsCard",
                            )
                        )
                    )
                ):
                    child.decompose()
                description = html_to_markdown(desc_node)

        # --- Metadata ---
        metadata = {}
        # Work arrangement from the Remote pill in the position header
        header_container = soup.find("div", class_="position-header-container-C7svv")
        if header_container:
            remote_pill = header_container.find("div", id="remote-location-pill")
            if remote_pill:
                label_span = remote_pill.find(
                    "span", class_="pills-module_label__yj2be"
                )
                if label_span:
                    arrangement = label_span.get_text(strip=True)
                    if arrangement:
                        metadata["work_arrangement"] = arrangement

        # --- Pay ---
        pay = None

        return {
            "title": title,
            "company_name": company_name,
            "employment_type": employment_type,
            "locations": locations,
            "categories": categories,
            "description": description,
            "metadata": metadata,
            "pay": pay,
        }
