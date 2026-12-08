from bs4 import BeautifulSoup

from adapters.adapters._markdown import html_to_markdown
from adapters.adapters.base import ExtractionAdapter


class JobsAppleComExtractionAdapter(ExtractionAdapter):
    rendered = True
    domains = ["jobs.apple.com"]

    def extract(self, html: str, url: str) -> dict:
        soup = BeautifulSoup(html, "html.parser")

        # --- title ---
        title_el = soup.find(id="jobdetails-postingtitle")
        title = title_el.get_text(strip=True) if title_el else ""

        # --- company_name ---
        company_name = "Apple"

        # --- locations ---
        location_el = soup.find(id="jobdetails-joblocation")
        locations: list[str] = []
        if location_el:
            loc_text = location_el.get_text(strip=True)
            if loc_text:
                locations = [loc_text]

        # --- categories (team / department) ---
        team_el = soup.find(id="jobdetails-teamname")
        categories: list[str] = []
        if team_el:
            team_text = team_el.get_text(strip=True)
            if team_text:
                categories = [team_text]

        # --- employment_type ---
        employment_type: str | None = None
        if title and "internship" in title.lower():
            employment_type = "Internship"

        # --- description (posting body) ---
        section = soup.find("section", class_="hyperlink-underline")
        if section:
            # Remove any non-body child nodes (apply widgets, share bars,
            # related-jobs) that may be injected into the container.
            for child in list(section.children):
                if getattr(child, "name", None) is None:
                    continue
                tag = child.name
                cls = " ".join(child.get("class", []))
                child_id = child.get("id", "")
                # Skip apply / share / related-jobs widgets
                if (
                    "apply" in child_id.lower()
                    or "share" in child_id.lower()
                    or "related" in child_id.lower()
                    or "jobdetailheader-actions" in child_id
                    or "jobdetailfooter" in child_id
                    or "jd-header-actions" in cls
                    or "fav-label" in cls
                    or "shareJob" in child_id
                ):
                    child.decompose()
            description = html_to_markdown(section)
        else:
            description = ""

        # --- metadata ---
        metadata: dict = {}

        # --- pay ---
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
