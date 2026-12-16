"""Sainsbury's scraper.

Requests the data the category pages' own JavaScript loads (the 'rsc' request described in the
office-hour notes), without cookies or tracking headers. Saves every page of every category raw;
parsing happens later from the saved files.

Source: https://www.sainsburys.co.uk/groceries/browse/...
Gluten-free side: Sainsbury's "certified gluten free" filter (allergy:certified gluten free).
"""

import json
import re
import time
from urllib.parse import urlparse

import requests

from scrapers.common import save_raw

HEADERS = {
    'Pragma': 'no-cache',
    'Accept': '*/*',
    'Sec-Fetch-Dest': 'empty',
    'Sec-Fetch-Site': 'same-origin',
    'Accept-Language': 'en-GB,en;q=0.9',
    'Cache-Control': 'no-cache',
    'Sec-Fetch-Mode': 'cors',
    'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.6.2 Safari/605.1.15',
    'Referer': 'https://www.sainsburys.co.uk/groceries/browse/bakery/bread/c:1018785?aka=1',
    'next-router-state-tree': '%5B%22%22%2C%7B%22children%22%3A%5B%22groceries%22%2C%7B%22children%22%3A%5B%22browse%22%2C%7B%22children%22%3A%5B%5B%22categorySlug%22%2C%22bakery%2Fbread%2Fc%253A1018785%2Fopt%2Fpage%253A2%22%2C%22c%22%2Cnull%5D%2C%7B%22children%22%3A%5B%22__PAGE__%22%2C%7B%7D%2Cnull%2Cnull%2C0%5D%7D%2Cnull%2C%22refetch%22%2C4%5D%7D%2Cnull%2Cnull%2C8%5D%7D%2Cnull%2Cnull%2C8%5D%7D%2Cnull%2Cnull%2C24%5D',
    'next-url': '/groceries/browse/bakery/bread/c%3A1018785',
    'Priority': 'u=3, i',
    'rsc': '1',
}

MAX_PAGES = 20

# (name, link copied from the browser). Names: letters, numbers, hyphens; never "-p" + number.
CATEGORIES = [
    ("beer-all",     "https://www.sainsburys.co.uk/groceries/browse/beer-wine-and-spirits/beer/c:1019285"),
    ("beer-cgf",     "https://www.sainsburys.co.uk/groceries/browse/beer-wine-and-spirits/beer/c:1019285/allergy:certified%20gluten%20free"),
    ("biscuits-all", "https://www.sainsburys.co.uk/groceries/browse/snacks-sweets-and-treats/biscuits-and-cookies/c:1019474"),
    ("biscuits-cgf", "https://www.sainsburys.co.uk/groceries/browse/snacks-sweets-and-treats/biscuits-and-cookies/c:1019474/allergy:certified%20gluten%20free"),
    ("bread-all",    "https://www.sainsburys.co.uk/groceries/browse/bakery/bread/c:1018785"),
    ("bread-cgf",    "https://www.sainsburys.co.uk/groceries/browse/bakery/bread/c:1018785/allergy:certified%20gluten%20free"),
    ("flour-all",    "https://www.sainsburys.co.uk/groceries/browse/food-cupboard/flour/c:1019821"),
    ("flour-cgf",    "https://www.sainsburys.co.uk/groceries/browse/food-cupboard/flour/c:1019821/allergy:certified%20gluten%20free"),
    ("pasta-all",    "https://www.sainsburys.co.uk/groceries/browse/food-cupboard/pasta/c:1019784"),
    ("pasta-cgf",    "https://www.sainsburys.co.uk/groceries/browse/food-cupboard/pasta/c:1019784/allergy:certified%20gluten%20free"),
]


def split_url(url):
    """Turn a Sainsbury's browse link into the base request URL (slug, ID and any filter)."""
    path = urlparse(url).path
    m = re.match(r"/groceries/browse/(.+?)/c:(\d+)(?:/(.*))?$", path)
    if not m:
        raise ValueError(f"Not a Sainsbury's browse URL: {url}")
    base = f"https://www.sainsburys.co.uk/groceries/browse/{m.group(1)}/c:{m.group(2)}"
    if m.group(3):
        base += "/" + m.group(3).strip("/")
    return base


def find_products(obj, in_listing=False):
    """Yield (product, source): 'listing' for the productImpressions list, 'other' elsewhere."""
    if isinstance(obj, dict):
        if "sainId" in obj and "product_uid" in obj and "name" in obj:
            yield obj, ("listing" if in_listing else "other")
            return
        listing = in_listing or obj.get("eventName") == "productImpressions"
        for v in obj.values():
            yield from find_products(v, listing)
    elif isinstance(obj, list):
        for v in obj:
            yield from find_products(v, in_listing)


def product_ids(text):
    """Product IDs in one response: (in the main product list, elsewhere such as carousels)."""
    listing, other = set(), set()
    for line in text.splitlines():
        _, sep, rest = line.partition(":")
        if not sep or rest[:1] not in "[{":
            continue
        try:
            data = json.loads(rest)
        except json.JSONDecodeError:
            continue
        for p, source in find_products(data):
            (listing if source == "listing" else other).add(p["product_uid"])
    return listing, other


def get_page(page_url, retries=2, wait=10):
    """Request one page; retry if it errors or comes back without a product list."""
    for attempt in range(retries + 1):
        r = requests.get(page_url, params={"aka": "1"}, headers=HEADERS, timeout=30)
        r.encoding = "utf-8"
        if r.status_code == 200 and "productImpressions" in r.text:
            return r
        if attempt < retries:
            print(f"    retrying ({r.status_code}, no product list) in {wait}s")
            time.sleep(wait)
    return r


def fetch_category(name, url, out_dir):
    base = split_url(url)
    total, ended_naturally, last_status = None, False, None
    listing_ids, all_ids = set(), set()
    for page in range(1, MAX_PAGES + 1):
        page_url = base if page == 1 else f"{base}/opt/page:{page}"
        r = get_page(page_url)
        last_status = r.status_code
        if r.status_code != 200:
            print(f"  {name} page {page}: status {r.status_code}")
            break
        page_listing, page_other = product_ids(r.text)
        n = len(page_listing)
        if total is None:
            found = re.findall(r'"data_productList_numberOfProducts":(\d+)', r.text)
            total = int(found[0]) if found else None
        print(f"  {name} page {page}: {n} products in list, {len(page_other - page_listing)} elsewhere on page")
        if n == 0:
            ended_naturally = True
            break
        save_raw(out_dir, f"{name}-p{page}.txt", r.text)
        listing_ids |= page_listing
        all_ids |= page_listing | page_other
        if total is not None and len(all_ids) >= total:
            ended_naturally = True   # every product in the total has been saved
            break
        time.sleep(1)

    # Sainsbury's total includes products shown only in carousels on the category page, so
    # completeness compares the total with every product saved (main list + carousels, unique).
    # Carousels can also hold adverts for products outside the category, so a small allowance
    # remains for the rare case where a counted product appears nowhere on the pages.
    collected_all = len(all_ids)
    shortfall = (total - collected_all) if total is not None else None
    complete = ended_naturally and total is not None and collected_all > 0 and (
        collected_all >= total or shortfall <= max(5, 0.02 * total))
    return {"section": name, "collected": len(listing_ids), "collected_incl_carousels": collected_all,
            "site_total": total, "shortfall": shortfall, "ended_naturally": ended_naturally,
            "last_status": last_status, "complete": complete}


def scrape(out_dir):
    summary = []
    for name, url in CATEGORIES:
        summary.append(fetch_category(name, url, out_dir))
        time.sleep(1)
    return summary
