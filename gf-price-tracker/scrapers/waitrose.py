"""Waitrose scraper.

Requests the product data the Waitrose site loads (productcontent/browse API). No cookies needed;
'Authorization: Bearer unauthenticated' is a fixed label for logged-out visitors, not a token.

Gluten-free side: Waitrose's "No Gluten" filter (Suitable for those avoiding gluten).
"""

import time

import requests

from scrapers.common import save_raw

URL = "https://www.waitrose.com/api/content-prod/v2/cms/publish/productcontent/browse/-1"
PARAMS = {"clientType": "WEB_APP"}
HEADERS = {
    "Accept": "application/json",
    "Content-Type": "application/json",
    "Authorization": "Bearer unauthenticated",
    "Origin": "https://www.waitrose.com",
    "Referer": "https://www.waitrose.com/ecom/shop/browse/groceries",
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.6.2 Safari/605.1.15",
}
GF_FILTER = {
    "text": "No Gluten",
    "value": "Suitable_for_those_avoiding_gluten",
    "id": "suitableforthoseavoidingglutenfilter",
    "group": "DIETARY_AND_LIFESTYLE",
}
PAGE_SIZE = 48
MAX_PAGES = 20
SORT_BY = "TOP_RATED"

# (product type, category ID). Biscuits: subcategories of Biscuits & Crackers (300640),
# leaving out Crackers & Savoury (347071) and Snack Bars (300687).
CATEGORIES = [
    ("bread",    "300121"),
    ("pasta",    "300704"),
    ("flour",    "300720"),
    ("beer",     "300469"),
    ("biscuits", "300680"),   # Everyday Biscuits
    ("biscuits", "300679"),   # Luxury Biscuits
    ("biscuits", "347064"),   # Chocolate & Sweet Biscuits
    ("biscuits", "347077"),   # Healthier Biscuits & Free From
    ("biscuits", "300684"),   # Cookies
    ("biscuits", "301112"),   # Biscuit Selections
    ("biscuits", "264176"),   # Lunchbox Biscuits
    ("biscuits", "240177"),   # No.1 Biscuits
]


def make_payload(category_id, start=0, gf=False):
    return {"customerSearchRequest": {"queryParams": {
        "category": category_id,
        "filterTags": [GF_FILTER] if gf else [],
        "size": PAGE_SIZE,
        "start": start,
        "sortBy": SORT_BY,
    }}}


def listed_products(data):
    """searchProduct items that aren't sponsored."""
    return [item["searchProduct"] for item in data.get("componentsAndProducts", [])
            if "searchProduct" in item and not item["searchProduct"].get("sponsored")]


def post_page(payload, retries=2, wait=10):
    """POST one request; retry if it errors."""
    for attempt in range(retries + 1):
        r = requests.post(URL, params=PARAMS, headers=HEADERS, json=payload, timeout=30)
        if r.status_code == 200:
            return r
        if attempt < retries:
            print(f"    retrying (status {r.status_code}) in {wait}s")
            time.sleep(wait)
    return r


def fetch_category(product_type, category_id, gf, out_dir):
    name = f"{product_type}-{'gf' if gf else 'all'}-{category_id}"
    total, collected = None, 0
    for page in range(1, MAX_PAGES + 1):
        r = post_page(make_payload(category_id, (page - 1) * PAGE_SIZE, gf))
        if r.status_code != 200:
            print(f"  {name} page {page}: status {r.status_code}")
            break
        data = r.json()
        n = len(listed_products(data))
        if total is None:
            total = data.get("totalMatches")
        print(f"  {name} page {page}: {n} products")
        if n == 0:
            break
        save_raw(out_dir, f"{name}-p{page}.json", data)
        collected += n
        if total is not None and collected >= total:
            break
        time.sleep(1)
    return {"section": name, "collected": collected, "site_total": total,
            "complete": total is not None and collected >= total}


def scrape(out_dir):
    summary = []
    for product_type, category_id in CATEGORIES:
        for gf in (False, True):
            summary.append(fetch_category(product_type, category_id, gf, out_dir))
            time.sleep(1)
    return summary
