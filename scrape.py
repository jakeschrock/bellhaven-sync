"""
scrape.py - pulls every Bellhaven location from the public website.

How it finds locations:
  1. Walks the "Our Communities" directory, following the "Next" link page by page.
  2. Also collects any community link on the homepage (new communities are
     sometimes announced there before they reach the directory).
  3. Opens each community's own page and reads name, address and care offerings.
"""
import re

import requests
from bs4 import BeautifulSoup

SITE_URL = "https://analyst-assessment-production.up.railway.app"


def get_page(path):
    resp = requests.get(SITE_URL + path, timeout=30)
    resp.raise_for_status()
    return BeautifulSoup(resp.text, "html.parser")


def community_links(soup):
    """All links on a page that point to a single community, e.g. /communities/bellhaven-of-goshen."""
    return [a["href"] for a in soup.find_all("a", href=True)
            if re.fullmatch(r"/communities/[\w-]+", a["href"])]


def find_location_links():
    links = []
    # 1. The directory, page by page
    path = "/communities"
    while path:
        soup = get_page(path)
        links += community_links(soup)
        next_link = soup.find("a", string=re.compile("Next"))
        path = next_link["href"] if next_link else None
    # 2. The homepage
    links += community_links(get_page("/"))
    # Remove repeats but keep the order
    return list(dict.fromkeys(links))


def parse_location(path):
    """Read one community page into a dict."""
    soup = get_page(path)
    details = {}
    for dt in soup.select("dl.detail dt"):
        details[dt.get_text(strip=True)] = dt.find_next_sibling("dd")

    # The address block looks like: "210 Orchard Lane<br>Maplewood, OH 44280"
    street, city_line = details["Address"].get_text("\n", strip=True).split("\n")[:2]
    city, state, zip_code = re.fullmatch(r"(.+),\s*([A-Z]{2})\s+(\d{5})", city_line).groups()

    def text(label):
        return details[label].get_text(" ", strip=True) if label in details else ""

    return {
        "slug": path.rsplit("/", 1)[-1],
        "url": SITE_URL + path,
        "name": soup.find("h1").get_text(strip=True),
        "street": street,
        "city": city,
        "state": state,
        "zip": zip_code,
        "care_offerings": [b.get_text(strip=True) for b in details["Care Offerings"].select(".badge")],
        "administrator": text("Administrator"),
        "phone": text("Phone"),
    }


def scrape_locations():
    return [parse_location(link) for link in find_location_links()]


if __name__ == "__main__":
    for loc in scrape_locations():
        print(loc["name"], "|", loc["street"], loc["city"], loc["state"], loc["zip"], "|", loc["care_offerings"])
