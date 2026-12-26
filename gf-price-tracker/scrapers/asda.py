"""Asda scraper.

Asda's listings come from Algolia (ASDA_PRODUCTS index). The key is the public search-only key the
Asda website sends to every visitor; it can only read the product index. If requests start failing
with 403, collect the current key from the browser (Network tab > Algolia request > Request Headers)
and record the change in CHANGELOG.md.

Gluten-free status is read from each product (lifestyle tag or sticker) in parsing, so food needs only
the standard section. Beer also needs the Gluten Free Beer shelf: those beers aren't in "View All".
"""

import time

import requests

from scrapers.common import save_raw

ALGOLIA_URL = "https://8i6wskccnv-dsn.algolia.net/1/indexes/ASDA_PRODUCTS/query"
HEADERS = {
    "x-algolia-application-id": "8I6WSKCCNV",
    "x-algolia-api-key": "03e4272048dd17f771da37b57ff8a75e",
    "Content-Type": "application/json",
    "Origin": "https://www.asda.com",
    "Referer": "https://www.asda.com/",
}
STORE = "4565"
HITS_PER_PAGE = 1000
MAX_PAGES = 10

# Asda's "View All Beer, Lager & Ales" page turned out not to contain every beer (e.g. Peroni Nastro
# Azzurro is listed elsewhere in Beer, Lager & Ales). Set BEER_DEPT_ID to the DEPT_ID of
# "Beer, Lager & Ales" to fetch the whole department instead; while it is None, the old page is used.
BEER_DEPT_ID = "1215345814764"   # Beer, Lager & Ales (408 products vs 117 on "View All")

# (name, taxonomy level, ID, page taxonomy or None)
SECTIONS = [
    ("beer-all",     "DEPT_ID", BEER_DEPT_ID, None) if BEER_DEPT_ID else
    ("beer-all",     "AISLE_ID", "1215686251329", "Beer, Wine & Spirits > Beer, Lager & Ales > View All Beer, Lager & Ales"),
    ("beer-gfshelf", "AISLE_ID", "1215684641138", "Beer, Wine & Spirits > Beer, Lager & Ales > Gluten Free Beer"),
    # Whole departments where gluten-free products are filed outside the main aisle
    # (e.g. Schar Farmhouse Seeded under "Wholemeal & Seeded Rolls", Free From cookies under
    # "Gluten Free Food & Drink"). Rolls, cereal bars, crackers etc. are flagged in parsing.
    ("bread-all",    "DEPT_ID",  "1215686354847", None),   # Bread & Rolls (215 products)
    ("pasta-all",    "AISLE_ID", "1215337189706", "Food Cupboard > Rice, Pasta & Noodles > Pasta"),
    ("flour-all",    "AISLE_ID", "1215686261440", "Food Cupboard > Home Baking > Flour"),
    ("biscuits-all", "DEPT_ID",  "1215686353224", None),   # Biscuits (535 products)
]

ATTRIBUTES = ["NAME", "BRAND", "CIN", "PACK_SIZE", "SIZE_DESC", "PRICES.EN", "PROMOS.EN", "REWARDS",
              "IS_SPONSORED", "ALCOHOL_TYPE", "LIFESTYLES", "NUTRITIONAL_INFO", "PRIMARY_TAXONOMY",
              "PAGE_TAXONOMY", "START_DATE", "END_DATE", "ICONS", "LABEL"]


def payload(section_id, page_taxonomy=None, page=0, level="AISLE_ID"):
    now = int(time.time())   # the site's filter excludes products not yet on sale or ended
    filters = (
        f"(STATUS:A OR STATUS:I) AND NOT DISPLAY_ONLINE:false AND NOT UNTRAITED_STORES:{STORE} "
        f"AND (IS_FTO=0 OR PURCHASE_END_DATE_FTO > {now}) "
        f"AND (START_DATE<{now} OR CS_YES=1) AND END_DATE>{now} "
        f"AND ( PRIMARY_TAXONOMY.{level}:'{section_id}' OR SECONDARY_TAXONOMY.{level}:{section_id} )"
    )
    if page_taxonomy:
        filters += f' AND PAGE_TAXONOMY: "{page_taxonomy}"'
    return {
        "query": "",
        "clickAnalytics": False,   # keep the scraper out of Asda's search statistics
        "analytics": False,
        "hitsPerPage": HITS_PER_PAGE,
        "page": page,
        "optionalFilters": [f"STOCK.{STORE}:1<score=50000>"],
        "facets": ["BRAND", "NUTRITIONAL_INFO.*", "PRIMARY_TAXONOMY.AISLE_NAME", "PRIMARY_TAXONOMY.SHELF_NAME"],
        "attributesToRetrieve": ATTRIBUTES,
        "filters": filters,
        "ruleContexts": ["region_EN"],
    }


def post_page(body, retries=2, wait=10):
    """POST one request; retry if it errors."""
    for attempt in range(retries + 1):
        r = requests.post(ALGOLIA_URL, headers=HEADERS, json=body, timeout=30)
        if r.status_code == 200:
            return r
        if attempt < retries:
            print(f"    retrying (status {r.status_code}) in {wait}s")
            time.sleep(wait)
    return r


def fetch_section(name, level, section_id, page_taxonomy, out_dir):
    total, collected, page, n_pages = None, 0, 0, 1
    while page < n_pages and page < MAX_PAGES:
        r = post_page(payload(section_id, page_taxonomy, page, level))
        if r.status_code != 200:
            print(f"  {name} page {page + 1}: status {r.status_code}")
            break
        data = r.json()
        hits = data.get("hits", [])
        total, n_pages = data.get("nbHits"), data.get("nbPages", 1)
        print(f"  {name} page {page + 1}: {len(hits)} products")
        if not hits:
            break
        save_raw(out_dir, f"{name}-p{page + 1}.json", data)
        collected += len(hits)
        page += 1
        time.sleep(1)
    return {"section": name, "collected": collected, "site_total": total,
            "complete": total is not None and collected >= total}


def scrape(out_dir):
    summary = []
    for name, level, section_id, page_taxonomy in SECTIONS:
        summary.append(fetch_section(name, level, section_id, page_taxonomy, out_dir))
    return summary
