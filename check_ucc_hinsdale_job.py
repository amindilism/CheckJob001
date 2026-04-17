"""Check whether Union Church of Hinsdale has posted a job on the UCC opportunity search site.

Usage:
    python check_ucc_hinsdale_job.py

Exit codes:
    0 - at least one matching posting was found
    1 - no matching postings were found
    2 - the site could not be reached or parsed
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from typing import Iterable
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

SEARCH_URL = "https://oppsearch.ucc.org/web/fastsearch.aspx"

CHURCH_NAME = "Union Church of Hinsdale"
CITY = "Hinsdale"
STATE = "IL"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/122.0.0.0 Safari/537.36"
    ),
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "image/avif,image/webp,*/*;q=0.8"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}


@dataclass
class Posting:
    church: str
    location: str
    position: str
    link: str

    def matches_hinsdale(self) -> bool:
        haystack = f"{self.church} {self.location}".lower()
        if CHURCH_NAME.lower() in haystack:
            return True
        return "hinsdale" in haystack and ("il" in haystack or "illinois" in haystack)


def get_aspnet_state(soup: BeautifulSoup) -> dict[str, str]:
    """Extract ASP.NET hidden form fields needed for postbacks."""
    fields = {}
    for name in ("__VIEWSTATE", "__VIEWSTATEGENERATOR", "__EVENTVALIDATION"):
        el = soup.find("input", {"name": name})
        if el and el.get("value") is not None:
            fields[name] = el["value"]
    return fields


def fetch_initial(session: requests.Session) -> BeautifulSoup:
    resp = session.get(SEARCH_URL, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    return BeautifulSoup(resp.text, "html.parser")


def submit_search(
    session: requests.Session, soup: BeautifulSoup, keyword: str
) -> BeautifulSoup:
    """Submit the fast-search form with a keyword. Falls back to GET if no form."""
    form = soup.find("form")
    if form is None:
        return soup

    action = form.get("action") or SEARCH_URL
    post_url = urljoin(SEARCH_URL, action)

    payload: dict[str, str] = {}
    for inp in form.find_all("input"):
        name = inp.get("name")
        if not name:
            continue
        itype = (inp.get("type") or "text").lower()
        if itype in ("submit", "button", "image"):
            continue
        payload[name] = inp.get("value", "")
    for sel in form.find_all("select"):
        name = sel.get("name")
        if not name:
            continue
        selected = sel.find("option", selected=True)
        payload[name] = selected["value"] if selected and selected.get("value") else ""

    payload.update(get_aspnet_state(soup))

    for name in list(payload.keys()):
        lowered = name.lower()
        if any(token in lowered for token in ("keyword", "search", "txt", "query")):
            payload[name] = keyword

    submit = form.find("input", {"type": "submit"})
    if submit and submit.get("name"):
        payload[submit["name"]] = submit.get("value", "Search")

    resp = session.post(post_url, data=payload, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    return BeautifulSoup(resp.text, "html.parser")


def extract_postings(soup: BeautifulSoup) -> list[Posting]:
    """Pull posting rows out of the results table.

    The UCC site renders results inside one or more tables. We look for rows that
    contain both a position/title link and recognizable location or church text.
    """
    postings: list[Posting] = []
    seen: set[tuple[str, str, str]] = set()

    for table in soup.find_all("table"):
        for row in table.find_all("tr"):
            cells = [c.get_text(" ", strip=True) for c in row.find_all(["td", "th"])]
            if len(cells) < 2:
                continue
            link_el = row.find("a", href=True)
            if not link_el:
                continue
            text_blob = " | ".join(cells)
            church = ""
            location = ""
            position = link_el.get_text(" ", strip=True)
            for cell in cells:
                if re.search(r",\s*[A-Z]{2}\b", cell) and not location:
                    location = cell
                elif "church" in cell.lower() and not church:
                    church = cell
            if not (church or location) and "hinsdale" not in text_blob.lower():
                continue
            link = urljoin(SEARCH_URL, link_el["href"])
            key = (church, location, position)
            if key in seen:
                continue
            seen.add(key)
            postings.append(
                Posting(church=church, location=location, position=position, link=link)
            )
    return postings


def find_hinsdale_matches(postings: Iterable[Posting]) -> list[Posting]:
    return [p for p in postings if p.matches_hinsdale()]


def fallback_text_scan(soup: BeautifulSoup) -> bool:
    """Last-resort check: look for the church name anywhere in the rendered text."""
    text = soup.get_text(" ", strip=True).lower()
    if CHURCH_NAME.lower() in text:
        return True
    return bool(re.search(r"hinsdale[^a-z]{0,40}(il|illinois)", text))


def main() -> int:
    session = requests.Session()
    try:
        initial = fetch_initial(session)
    except requests.RequestException as exc:
        print(f"ERROR: could not reach {SEARCH_URL}: {exc}", file=sys.stderr)
        return 2

    pages = [initial]
    for keyword in (CHURCH_NAME, CITY):
        try:
            pages.append(submit_search(session, initial, keyword))
        except requests.RequestException as exc:
            print(f"WARN: search for '{keyword}' failed: {exc}", file=sys.stderr)

    all_matches: list[Posting] = []
    text_hit = False
    for page in pages:
        all_matches.extend(find_hinsdale_matches(extract_postings(page)))
        if not text_hit:
            text_hit = fallback_text_scan(page)

    deduped: list[Posting] = []
    seen: set[tuple[str, str, str]] = set()
    for p in all_matches:
        key = (p.church, p.location, p.position)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(p)

    if deduped:
        print(f"FOUND: {len(deduped)} posting(s) for {CHURCH_NAME}:")
        for p in deduped:
            print(f"  - {p.position}")
            if p.church:
                print(f"      church:   {p.church}")
            if p.location:
                print(f"      location: {p.location}")
            print(f"      link:     {p.link}")
        return 0

    if text_hit:
        print(
            f"POSSIBLE MATCH: '{CHURCH_NAME}' or 'Hinsdale, {STATE}' appears on the "
            "page but could not be parsed into a structured row. Visit "
            f"{SEARCH_URL} to confirm."
        )
        return 0

    print(f"No postings found for {CHURCH_NAME} on {SEARCH_URL}.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
