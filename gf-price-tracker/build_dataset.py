"""
build_dataset.py - turn every saved raw page into a set of linked CSV tables.

Usage (from the gf-price-tracker folder):   python build_dataset.py

Reads   data/raw/<date>/<retailer>/*.gz      (every date; one run per retailer per day)
        config/gf_overrides.csv              (optional: hand-checked corrections; override = gf, not_gf, exclude or include)
        config/pairs.csv                     (optional: gluten-free / standard matches, made by hand)
        config/pack_size_overrides.csv       (optional: pack sizes the data doesn't give; product_key, pack_size, pack_unit, reason)
Writes  data/processed/
          prices.csv           one row per product per day          key: date + product_key
          offers.csv           one row per offer per product per day
          products.csv         one row per product                  key: product_key
          stores.csv           one row per retailer                 key: store_id
          categories.csv       one row per product type             key: category_id
          pairs.csv            validated gluten-free / standard matches (from config/pairs.csv)
          pair_candidates.csv  suggested matches, to help fill in config/pairs.csv

Rerun it whenever new data has arrived; it rebuilds every table from scratch.
"""

import csv
import datetime
import difflib
import glob
import gzip
import json
import os
import re
import unicodedata
from collections import Counter, defaultdict

RAW_DIR = os.path.join("data", "raw")
OUT_DIR = os.path.join("data", "processed")
OVERRIDES = os.path.join("config", "gf_overrides.csv")
PAIRS = os.path.join("config", "pairs.csv")
PACK_SIZES = os.path.join("config", "pack_size_overrides.csv")   # optional: product_key, pack_size, pack_unit, reason

STORES = [
    {"store_id": "sainsburys", "name": "Sainsbury's",
     "gf_definition": "Sainsbury's 'certified gluten free' filter, or a gluten-free claim on the product; corrected by hand checks",
     "method": "Category pages' data requests (Next.js), no cookies"},
    {"store_id": "waitrose", "name": "Waitrose",
     "gf_definition": "Waitrose's 'No Gluten' filter (Suitable for those avoiding gluten), or a gluten-free claim on the product; corrected by hand checks",
     "method": "Waitrose product API (productcontent/browse), no cookies"},
    {"store_id": "asda", "name": "Asda",
     "gf_definition": "'Gluten free' lifestyle tag or 'Gluten Free' sticker, or a gluten-free claim on the product; corrected by hand checks",
     "method": "Algolia search index used by asda.com, public search key, no cookies"},
]
CATEGORIES = [
    {"category_id": "bread", "name": "Bread", "comparison_unit": "kg"},
    {"category_id": "pasta", "name": "Pasta (incl. gnocchi, tagged in subtype)", "comparison_unit": "kg"},
    {"category_id": "flour", "name": "Flour", "comparison_unit": "kg"},
    {"category_id": "biscuits", "name": "Sweet biscuits", "comparison_unit": "kg"},
    {"category_id": "beer", "name": "Beer", "comparison_unit": "litre"},
]
KNOWN_CATEGORIES = {c["category_id"] for c in CATEGORIES}

OWN_LABEL = {
    "sainsburys": r"sainsbury|taste the difference",
    "waitrose": r"waitrose|\bno\.?\s?1\b|duchy",
    "asda": r"asda|exceptional|extra special|just essentials",
}
FREE_FROM = re.compile(r"free ?from", re.I)
GF_NAME = re.compile(r"gluten[ -]?free|free from gluten|\bw?gf\b", re.I)
# Brands that make only gluten-free products (brands that make both, e.g. Warburtons, are not listed)
GF_BRANDS = re.compile(r"sch[aä]r|\bgenius\b|\bpromise\b|juvela|glutafin|\bbfree\b|newburn|lazy day|rhythm ?108", re.I)
# Scope: products listed in a category that aren't what the category compares
NOT_BISCUIT = re.compile(r"\bbars?\b|flapjack|protein ball|kit ?kat|chocolate squares|\bsweets\b|madeleine|"
                         r"mini rolls|cake bar|breakfast bakes|macaroon", re.I)
# Traybakes and bakes shelved with biscuits
TRAYBAKE = re.compile(r"millionaire|traybake|tiffin|rocky road|crispies|flapjack|brownie|blondie", re.I)
SINGLE_PORTION_G = 60      # biscuit packs under 60g are single-portion snacks, not packs of biscuits
# Snack-bar brands whose products in biscuit sections are bars, even when the name doesn't say so
SNACK_BAR_BRANDS = re.compile(r"\bkind\b|eat natural|\bnakd\b|\btrek\b|nature valley|\bbounce\b|"
                              r"deliciously ella|bio ?& ?me|\bgraze\b|grenade", re.I)
# Asda aisles inside the Biscuits department that are outside the biscuit comparison
ASDA_NOT_BISCUIT_AISLES = {"cereal bars", "crackers & rice cakes", "crackers", "on the go breakfast",
                           "baby snacks (under 12 months)", "toddler snacks (12+ months)", "kids snacks (3+ years)",
                           "multipack chocolate", "sharing crisps", "sharing chocolate bars", "cake bars & mini rolls",
                           "protein bars & snacks", "sports nutrition", "european breads & croissants"}
NOT_LOAF = re.compile(r"\brolls?\b|\bbuns?\b|\bthins\b|bagels?|\bbaps?\b|hot dog|\bwraps?\b|pitta|flatbread|"
                      r"\bnaans?\b|croissant|crumpet|english muffin|pancake|teacake|crumpets|"
                      r"fruit loaf|malt loaf|fruit bread|fruited", re.I)   # sweet fruit loaves: shelved with teacakes
LOAF_IN_FLOUR = re.compile(r"\bbread\b|\bloaf\b|sourdough|bloomer|baguette", re.I)
FLOUR_WORDS = re.compile(r"flour|\bmix\b|mixes|starter|yeast", re.I)
# Not flour: raising agents, suet, thickeners and ready mixes (bread, crumble, dumpling, batter, stuffing)
NOT_FLOUR = re.compile(r"\byeast\b|baking powder|bicarbonate|cream of tartar|\bsuet\b|thickening|granules|"
                       r"\bmix\b|\bmixes\b|crumble|dumpling|batter|stuffing", re.I)
# Single-ingredient flours from grains/pulses without gluten: no wheat-flour equivalent to compare with
NATURALLY_GF_FLOUR = re.compile(r"corn ?flour|maize|gram flour|chickpea|ground rice|rice flour|coconut flour|"
                                r"almond flour|ground almond|buckwheat|tapioca|potato (flour|starch)|oat flour|teff|arrowroot|"
                                r"corn ?meal|polenta", re.I)
NOT_BEER = re.compile(r"ginger beer|pouring device|\bdevice\b|\bglass(es)?\b|gift set", re.I)
CIDER = re.compile(r"\b(cider|cyder)\b", re.I)
LOW_ALCOHOL = re.compile(r"0\.0%|0\.5%|alcohol[ -]free|low alcohol|\bzero\b", re.I)
SAVOURY = re.compile(r"cracker|crispbread|oatcake|rice cake|savoury|flatbread", re.I)
SIZE = re.compile(r"(?:(\d+)\s*[x×]\s*)?(\d+(?:\.\d+)?)\s*(kg|g|ml|cl|ltr|litres?|l)\b", re.I)
ABV = re.compile(r"(\d+(?:\.\d+)?)\s*%")


# ---------------------------------------------------------------- helpers

def read_gz(path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return f.read()


def iso_date(value):
    """ISO string or Unix timestamp -> 'YYYY-MM-DD', or None."""
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return datetime.datetime.fromtimestamp(float(value), datetime.timezone.utc).date().isoformat()
    return str(value)[:10]


def money(text):
    if not text:
        return None
    m = re.search(r"£\s*([\d,]+(?:\.\d+)?)", text)
    if m:
        return float(m.group(1).replace(",", ""))
    m = re.search(r"([\d.]+)\s*p\b", text)
    return float(m.group(1)) / 100 if m else None


def pack_size(*texts):
    """Total pack size in g or ml from text like '4 x 330ml', '400g', '1.5kg', '4X330ML'."""
    for text in texts:
        matches = list(SIZE.finditer(str(text or "")))
        if not matches:
            continue
        count, qty, unit = matches[-1].groups()
        qty = float(qty) * (int(count) if count else 1)
        unit = unit.lower()
        if unit == "kg":
            return qty * 1000, "g"
        if unit == "g":
            return qty, "g"
        if unit == "cl":
            return qty * 10, "ml"
        if unit in ("l", "ltr", "litre", "litres"):
            return qty * 1000, "ml"
        return qty, "ml"
    return None, None


def per_standard_unit(price, size, unit):
    """Price per kg (solids) or per litre (liquids), from our own pack size."""
    if price is None or not size:
        return None
    return round(price / (size / 1000), 4)


def exclusion(category, name, alcohol_type=None, shelf=None, aisle=None, brand=None, size_g=None):
    name = name or ""
    if category == "beer":
        if NOT_BEER.search(name):
            return "not beer"
        if CIDER.search(name) or "cider" in str(alcohol_type or "").lower():
            return "cider"
        abv = ABV.search(name)
        if LOW_ALCOHOL.search(name) or (abv and float(abv.group(1)) <= 0.5):
            return "low/no alcohol"
    if category == "biscuits" and (SAVOURY.search(name) or SAVOURY.search(str(shelf or ""))):
        return "savoury biscuit"
    if category == "biscuits" and str(aisle or "").lower() in ASDA_NOT_BISCUIT_AISLES:
        return f"not a biscuit (Asda aisle: {aisle})"
    if category == "bread" and NOT_LOAF.search(name):
        return "not a plain loaf (rolls, buns, wraps, fruit loaves etc.)"
    if category == "biscuits" and TRAYBAKE.search(name):
        return "not a biscuit (traybake)"
    if category == "biscuits" and size_g is not None and size_g < SINGLE_PORTION_G:
        return f"not a biscuit pack (single-portion snack, {size_g:g}g)"
    if category == "biscuits" and SNACK_BAR_BRANDS.search(f"{brand or ''} {name}"):
        return "not a biscuit (snack-bar brand)"
    if category == "biscuits" and NOT_BISCUIT.search(name):
        return "not a biscuit (bar, flapjack, confectionery)"
    if category == "flour" and NOT_FLOUR.search(name):
        return "not flour"
    if category == "flour" and NATURALLY_GF_FLOUR.search(name):
        return "naturally gluten-free flour (no wheat equivalent)"
    return None


def section_category(section):
    return section.split("-")[0]


# ---------------------------------------------------------------- Sainsbury's

def sainsburys_products(text):
    """Yield (product, source) from a saved response; source 'listing' or 'other' (carousels, adverts)."""
    def walk(obj, in_listing=False):
        if isinstance(obj, dict):
            if "sainId" in obj and "product_uid" in obj and "name" in obj:
                yield obj, ("listing" if in_listing else "other")
                return
            listing = in_listing or obj.get("eventName") == "productImpressions"
            for v in obj.values():
                yield from walk(v, listing)
        elif isinstance(obj, list):
            for v in obj:
                yield from walk(v, in_listing)

    for line in text.splitlines():
        _, sep, rest = line.partition(":")
        if not sep or rest[:1] not in "[{":
            continue
        try:
            data = json.loads(rest)
        except json.JSONDecodeError:
            continue
        yield from walk(data)


SAINSBURYS_BRANDS = set()      # brand names from the "Brand" filter on Sainsbury's category pages


def norm(text):
    """Lower-case, no accents, straight apostrophes, single spaces (Schär = Schar, McVitie’s = McVitie's)."""
    t = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", t.replace("’", "'").lower()).strip()


def sainsburys_brand_labels(text):
    """Collect the brand names listed in the page's 'Brand' filter."""
    labels = set()

    def walk(obj):
        if isinstance(obj, dict):
            if obj.get("key") == "nav_Brand" and isinstance(obj.get("values"), list):
                labels.update(v.get("label") for v in obj["values"] if isinstance(v, dict) and v.get("label"))
            for v in obj.values():
                walk(v)
        elif isinstance(obj, list):
            for v in obj:
                walk(v)

    for line in text.splitlines():
        _, sep, rest = line.partition(":")
        if sep and rest[:1] in "[{" and "nav_Brand" in rest:
            try:
                walk(json.loads(rest))
            except json.JSONDecodeError:
                pass
    return labels


def infer_brand(name, brands):
    """Sainsbury's product data has no brand field: use the longest known brand the name starts with,
    then 'Sainsbury's' for own-label, then the first word of the name."""
    n = norm(name)
    best = None
    for b in brands:
        nb = norm(b)
        if nb and (n == nb or n.startswith(nb + " ")) and (best is None or len(nb) > len(norm(best))):
            best = b
    if best:
        return best
    if n.startswith("sainsbury's") or n.startswith("sainsburys"):
        return "Sainsbury's"
    return str(name).split()[0] if name else None


def parse_sainsburys(path, section):
    out = []
    text = read_gz(path)
    SAINSBURYS_BRANDS.update(sainsburys_brand_labels(text))
    for p, source in sainsburys_products(text):
        retail = (p.get("retail_price") or {}).get("price")
        unit_now = p.get("unit_price") or {}
        unit_reg = p.get("original_unit_price") or unit_now
        promos = p.get("promotions") or []
        simple = [pr for pr in promos if pr.get("promo_group") == "simple"]
        if simple:
            regular, offer = simple[0].get("original_price"), retail
            reg_unit, off_unit = unit_reg.get("price"), unit_now.get("price")
        else:
            regular, offer, reg_unit, off_unit = retail, None, unit_reg.get("price"), None
        amount = unit_reg.get("measure_amount")
        unit = unit_reg.get("measure")
        unit_label = f"{amount}{unit}" if amount not in (None, 1) and unit else unit
        out.append({
            "retailer_product_id": str(p.get("product_uid")),
            "name": p.get("name"),
            "brand": None,
            "size_text": p.get("name"),
            "source": source,
            "regular_price": regular, "offer_price": offer,
            "regular_unit_price_retailer": reg_unit, "offer_unit_price_retailer": off_unit,
            "unit_retailer": unit_label,
            "offers": [{"offer_text": pr.get("strap_line"), "offer_type": pr.get("promo_type"),
                        "member_only": bool(pr.get("is_nectar")),
                        "offer_start": iso_date(pr.get("start_date")), "offer_end": iso_date(pr.get("end_date"))}
                       for pr in promos],
            "gf_signals": {"certified_gf_filter"} if section.endswith("-cgf") and source == "listing" else set(),
            "alcohol_type": None, "shelf": None, "aisle": None,
        })
    return out


# ---------------------------------------------------------------- Waitrose

WAITROSE_SAVE = re.compile(r"\s*save\s+(£\s*[\d.]+|[\d.]+\s*p)\s*", re.I)
WAITROSE_PCT = re.compile(r"\s*(\d+(?:\.\d+)?)\s*%\s*off\s*", re.I)
WAITROSE_FRACTION = re.compile(r"\s*(1/3|1/4|1/2|half)\s*(off|price)\s*", re.I)


def waitrose_prices(current, descriptions):
    """Waitrose's product data gives the price BEFORE a reduction (currentSaleUnitPrice) and labels the
    reduction ('Save 65p', '20% Off', '1/3 Off', 'Half Price'); its unit-price text already reflects the
    reduced price. Checked on waitrose.com: Jammie Dodgers 140g, data price £1.00 with 'Save 25p', shown on
    the site as 75p, 'Was £1.00', £5.36/kg. Returns (regular, offer); offer is None without a reduction.
    'Was £x' labels give the earlier price explicitly. Multibuys ('Any 3 for £6') are not reductions."""
    if not current:
        return current, None
    for d in descriptions:
        d = d or ""
        if d.lower().startswith("was"):
            was = money(d)
            return (was, current) if was and was > current else (current, None)
        m = WAITROSE_SAVE.fullmatch(d)
        if m:
            saving = money(m.group(1)) if "£" in m.group(1) else float(re.sub(r"[^\d.]", "", m.group(1))) / 100
            return (current, round(current - saving, 2)) if saving < current else (current, None)
        m = WAITROSE_PCT.fullmatch(d)
        if m and float(m.group(1)) < 100:
            return current, round(current * (1 - float(m.group(1)) / 100), 2)
        m = WAITROSE_FRACTION.fullmatch(d)
        if m:
            share = {"1/3": 1 / 3, "1/4": 1 / 4, "1/2": 1 / 2, "half": 1 / 2}[m.group(1).lower()]
            return current, round(current * (1 - share), 2)
    return current, None


def parse_waitrose(path, section):
    data = json.loads(read_gz(path))
    out = []
    for item in data.get("componentsAndProducts", []):
        p = item.get("searchProduct")
        if not p:
            continue
        current = ((p.get("currentSaleUnitPrice") or {}).get("price") or {}).get("amount")
        qualifier = p.get("displayPriceQualifier") or ""
        unit_now = money(qualifier)
        unit = qualifier.split("/", 1)[1].strip(" )") if "/" in qualifier else None
        promos = p.get("promotions") or []
        descriptions = [pr.get("promotionDescription") or "" for pr in promos]
        regular, offer = waitrose_prices(current, descriptions)
        if offer is not None:
            # the unit-price text reflects the price actually charged (the offer price)
            off_unit = unit_now
            reg_unit = round(unit_now * regular / offer, 2) if unit_now and offer else None
        else:
            reg_unit, off_unit = unit_now, None
        out.append({
            "retailer_product_id": str(p.get("lineNumber")),
            "name": p.get("name"),
            "brand": p.get("brand"),
            "size_text": p.get("size"),
            "source": "sponsored" if p.get("sponsored") else "listing",
            "regular_price": regular, "offer_price": offer,
            "regular_unit_price_retailer": reg_unit, "offer_unit_price_retailer": off_unit,
            "unit_retailer": unit,
            "offers": [{"offer_text": pr.get("promotionDescription"), "offer_type": pr.get("promotionTypeCode"),
                        "member_only": bool(pr.get("myWaitrosePromotion")),
                        "offer_start": None, "offer_end": iso_date(pr.get("promotionExpiryDate"))}
                       for pr in promos],
            "gf_signals": {"no_gluten_filter"} if "-gf-" in section and not p.get("sponsored") else set(),
            "alcohol_type": None, "shelf": None, "aisle": None,
        })
    return out


# ---------------------------------------------------------------- Asda

def parse_asda(path, section):
    data = json.loads(read_gz(path))
    out = []
    for h in data.get("hits", []):
        p = ((h.get("PRICES") or {}).get("EN")) or {}
        price, was = p.get("PRICE"), p.get("WASPRICE")
        unit_now = p.get("PRICEPERUOM")
        formatted = p.get("PRICEPERUOMFORMATTED") or ""
        unit = formatted.split("/", 1)[1].strip() if "/" in formatted else None
        price_cut = bool(was and price and was > price)
        if price_cut:
            regular, offer = was, price
            reg_unit = round(unit_now * was / price, 2) if unit_now else None
            off_unit = unit_now
        else:
            regular, offer, reg_unit, off_unit = price, None, unit_now, None
        promos = h.get("PROMOS")
        promos = (promos.get("EN") if isinstance(promos, dict) else promos) or []
        offers = []
        if price_cut:
            offers.append({"offer_text": p.get("OFFER") or "Price cut", "offer_type": "PRICE_CUT",
                           "member_only": False, "offer_start": None, "offer_end": None})
        offers += [{"offer_text": pr.get("NAME"), "offer_type": f"MULTIBUY_{pr.get('TYPE')}",
                    "member_only": False, "offer_start": iso_date(pr.get("START_DATE")),
                    "offer_end": iso_date(pr.get("END_DATE"))} for pr in promos]

        signals = set()
        if any("gluten free" in str(x).lower() for x in (h.get("LIFESTYLES") or [])):
            signals.add("lifestyle_tag")
        if "Gluten Free" in [i.get("ICON_NAME") for i in (h.get("ICONS") or [])]:
            signals.add("gf_sticker")
        ni = h.get("NUTRITIONAL_INFO") if isinstance(h.get("NUTRITIONAL_INFO"), dict) else {}
        if str(ni.get("NoGluten")) == "1":
            signals.add("no_gluten_attribute")      # evidence only: rejected as a definition
        if section.endswith("-gfshelf"):
            signals.add("gf_shelf")                 # evidence only
        tax = h.get("PRIMARY_TAXONOMY")
        tax = (tax[0] if isinstance(tax, list) and tax else tax) or {}

        out.append({
            "retailer_product_id": str(h.get("CIN")),
            "name": h.get("NAME"),
            "brand": h.get("BRAND"),
            "size_text": h.get("PACK_SIZE") or h.get("SIZE_DESC"),
            "source": "sponsored" if h.get("IS_SPONSORED") else "listing",
            "regular_price": regular, "offer_price": offer,
            "regular_unit_price_retailer": reg_unit, "offer_unit_price_retailer": off_unit,
            "unit_retailer": unit,
            "offers": offers,
            "gf_signals": signals,
            "alcohol_type": h.get("ALCOHOL_TYPE"),
            "shelf": tax.get("SHELF_NAME") if isinstance(tax, dict) else None,
            "aisle": tax.get("AISLE_NAME") if isinstance(tax, dict) else None,
        })
    return out


PARSERS = {"sainsburys": parse_sainsburys, "waitrose": parse_waitrose, "asda": parse_asda}
GF_RULES = {   # which signals make a product gluten-free at each retailer (before hand-check overrides)
    "sainsburys": {"certified_gf_filter"},
    "waitrose": {"no_gluten_filter"},
    "asda": {"lifestyle_tag", "gf_sticker"},
}


# ---------------------------------------------------------------- early notebook runs (before automation)

EARLY_DIR = os.path.join("data", "early")


def _f(x):
    try:
        return float(x) if x not in (None, "", "nan") else None
    except ValueError:
        return None


def parse_early_csv(path, store):
    """Parse a product table saved by the development notebooks (14-15 Dec 2026, same retailer
    data requests as the scrapers) into the same observations the raw parsers produce."""
    out = []
    with open(path, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            section = r.get("category") or ""
            regular, offer = _f(r.get("regular_price")), _f(r.get("offer_price"))
            reg_unit, off_unit = _f(r.get("regular_unit_price")), _f(r.get("offer_unit_price"))
            texts = [t.strip() for t in (r.get("offer_text") or "").split("|") if t.strip()]
            types = [t.strip() for t in (r.get("offer_type") or "").split("|")]
            if store == "waitrose" and offer is None:
                regular, offer = waitrose_prices(regular, texts)
                if offer is not None:
                    off_unit = reg_unit          # the saved unit price already reflects the reduction
                    reg_unit = round(off_unit * regular / offer, 2) if off_unit and offer else None
            member = str(r.get("offer_member_only") or r.get("offer_nectar_only") or "").lower() == "true"
            offers = [{"offer_text": t, "offer_type": types[i] if i < len(types) else None, "member_only": member,
                       "offer_start": iso_date(r.get("offer_start")), "offer_end": iso_date(r.get("offer_end"))}
                      for i, t in enumerate(texts)]
            signals = set()
            if store == "sainsburys" and section.endswith("-cgf") and r.get("source") == "listing":
                signals.add("certified_gf_filter")
            if store == "waitrose" and "-gf" in section:
                signals.add("no_gluten_filter")
            if store == "asda":
                if str(r.get("gf_lifestyle")).lower() == "true": signals.add("lifestyle_tag")
                if str(r.get("gf_icon")).lower() == "true": signals.add("gf_sticker")
                if str(r.get("gf_no_gluten")).lower() == "true": signals.add("no_gluten_attribute")
                if section.endswith("-gfshelf"): signals.add("gf_shelf")
            out.append({
                "section": section,
                "retailer_product_id": str(r.get("product_id") or ""),
                "name": r.get("product_name"), "brand": r.get("brand") or None,
                "size_text": r.get("size") or r.get("product_name"),
                "source": r.get("source") or "listing",
                "regular_price": regular, "offer_price": offer,
                "regular_unit_price_retailer": reg_unit, "offer_unit_price_retailer": off_unit,
                "unit_retailer": r.get("unit"), "offers": offers, "gf_signals": signals,
                "alcohol_type": r.get("alcohol_type"), "shelf": r.get("shelf_name"), "aisle": r.get("aisle_name"),
            })
    return out


# ---------------------------------------------------------------- main

def pick_runs(date_dir):
    """Choose, for each retailer and each section, which run of the day to use.

    With several runs on a day (folders like 'waitrose' and 'waitrose-1530'), each section is taken
    from the run that saved the most pages of that section, so a section that was cut short in one
    run is filled from another. On a tie, the latest run is used.
    Returns {retailer: {section: folder}}.
    """
    best = defaultdict(dict)                 # retailer -> section -> (pages, is_later_run, folder)
    for folder in os.listdir(date_dir):
        path = os.path.join(date_dir, folder)
        if not os.path.isdir(path):
            continue
        store = folder.split("-")[0]
        pages = Counter(os.path.basename(f).rsplit("-p", 1)[0] for f in glob.glob(os.path.join(path, "*.gz")))
        for section, n in pages.items():
            option = (n, folder != store, folder)
            if section not in best[store] or option > best[store][section]:
                best[store][section] = option
    return {store: {section: opt[2] for section, opt in sections.items()} for store, sections in best.items()}


def write_csv(name, rows, fields):
    path = os.path.join(OUT_DIR, name)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    print(f"  {name}: {len(rows)} rows")


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    prices, offers = {}, {}
    product_obs = defaultdict(list)          # product_key -> list of (date, observation, category)

    dates = sorted(d for d in os.listdir(RAW_DIR) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", d))
    early_dates = sorted(d for d in (os.listdir(EARLY_DIR) if os.path.isdir(EARLY_DIR) else [])
                         if re.fullmatch(r"\d{4}-\d{2}-\d{2}", d) and d not in dates)
    if early_dates:
        print(f"Adding {len(early_dates)} early notebook dates from {EARLY_DIR}: {', '.join(early_dates)}")

    def add_observation(date, store, obs, category, run):
        if not obs["retailer_product_id"] or obs["retailer_product_id"] == "None":
            return
        key = f"{store}:{obs['retailer_product_id']}"
        product_obs[key].append((date, obs, category))
        pk = (date, key)
        rank = {"listing": 0, "other": 1, "sponsored": 2}.get(obs["source"], 3)
        if pk not in prices or rank < prices[pk]["_rank"]:
            prices[pk] = {"date": date, "product_key": key, "store_id": store, "_rank": rank,
                          "source": obs["source"], "run": run, **{k: obs[k] for k in (
                              "regular_price", "offer_price", "regular_unit_price_retailer",
                              "offer_unit_price_retailer", "unit_retailer")},
                          "on_offer": bool(obs["offers"]) or obs["offer_price"] is not None}
            for o in obs["offers"]:
                offers[(date, key, o["offer_text"])] = {"date": date, "product_key": key, "store_id": store, **o}

    for date in early_dates:
        for path in sorted(glob.glob(os.path.join(EARLY_DIR, date, "*_products*.csv"))):
            store = os.path.basename(path).split("_")[0]
            if store not in PARSERS:
                continue
            for obs in parse_early_csv(path, store):
                add_observation(date, store, obs, section_category(obs["section"]), "early-notebook")
    print(f"Reading {len(dates)} scraped dates: {dates[0] if dates else '-'} to {dates[-1] if dates else '-'}")
    for date in dates:
        date_dir = os.path.join(RAW_DIR, date)
        for store, sections in pick_runs(date_dir).items():
            if store not in PARSERS:
                continue
            for section, folder in sorted(sections.items()):
              for path in sorted(glob.glob(os.path.join(date_dir, folder, f"{section}-p*.gz"))):
                if os.path.basename(path).rsplit("-p", 1)[0] != section:
                    continue                 # e.g. 'beer-all' must not pick up 'beer-all-extra' pages
                category = section_category(section)
                for obs in PARSERS[store](path, section):
                    if not obs["retailer_product_id"] or obs["retailer_product_id"] == "None":
                        continue
                    key = f"{store}:{obs['retailer_product_id']}"
                    product_obs[key].append((date, obs, category))
                    pk = (date, key)
                    # one price row per product per day; prefer the main list over carousels/adverts
                    rank = {"listing": 0, "other": 1, "sponsored": 2}.get(obs["source"], 3)
                    if pk not in prices or rank < prices[pk]["_rank"]:
                        prices[pk] = {"date": date, "product_key": key, "store_id": store, "_rank": rank,
                                      "source": obs["source"], "run": folder, **{k: obs[k] for k in (
                                          "regular_price", "offer_price", "regular_unit_price_retailer",
                                          "offer_unit_price_retailer", "unit_retailer")},
                                      "on_offer": bool(obs["offers"]) or obs["offer_price"] is not None}
                        for o in obs["offers"]:
                            offers[(date, key, o["offer_text"])] = {"date": date, "product_key": key,
                                                                    "store_id": store, **o}

    # ---- products: one row per product, from its most recent observation + all gluten-free evidence
    overrides = {}
    if os.path.exists(OVERRIDES):
        with open(OVERRIDES, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                overrides[f"{r['retailer'].strip()}:{str(r['product_id']).strip()}"] = r
    size_overrides = {}
    if os.path.exists(PACK_SIZES):
        with open(PACK_SIZES, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                size_overrides[r["product_key"].strip()] = (float(r["pack_size"]), r["pack_unit"].strip())
    # Brand list for Sainsbury's (whose product data has no brand field): the brands in Sainsbury's own
    # "Brand" filter, plus every brand Waitrose and Asda report, so the list is complete even if the
    # filter isn't in the saved pages
    KNOWN_BRANDS = set(SAINSBURYS_BRANDS)
    for obs_list in product_obs.values():
        for _, o, _ in obs_list:
            if o.get("brand") and not re.search(r"waitrose|asda|essential|free from", str(o["brand"]), re.I):
                KNOWN_BRANDS.add(str(o["brand"]).strip())
    print(f"Sainsbury's brands: {len(SAINSBURYS_BRANDS)} from its Brand filter, {len(KNOWN_BRANDS)} in total with Waitrose/Asda brands")
    products = []
    for key, observations in product_obs.items():
        store = key.split(":", 1)[0]
        date, latest, _ = max(observations, key=lambda t: t[0])
        if store == "sainsburys" and not latest["brand"]:
            latest = {**latest, "brand": infer_brand(latest["name"], KNOWN_BRANDS)}
        cats = Counter(c for _, _, c in observations if c in KNOWN_CATEGORIES)
        category = cats.most_common(1)[0][0] if cats else "other"
        # Retailers sometimes list a product in an unrelated section (e.g. a sourdough loaf in Sainsbury's
        # flour category): a loaf or bread found only in a flour section belongs in bread
        if category == "flour" and LOAF_IN_FLOUR.search(latest["name"] or "") and not FLOUR_WORDS.search(latest["name"] or ""):
            category = "bread"
        signals = set().union(*(o["gf_signals"] for _, o, _ in observations))
        name_says_gf = bool(GF_NAME.search(latest["name"] or "") or GF_NAME.search(latest["brand"] or "")
                            or GF_BRANDS.search(f"{latest['brand'] or ''} {latest['name'] or ''}"))
        # Gluten-free if the retailer tags it OR the product itself claims to be gluten-free (a
        # "gluten free" claim is only legal at <=20mg/kg gluten in the UK; dedicated gluten-free brands
        # count as a claim). Retailer filters missed claimed products (e.g. Schar at Waitrose).
        is_gf = bool(signals & GF_RULES[store]) or name_says_gf
        if category == "beer":
            # Retailer tags on beer proved unreliable (stouts, porters, lagers brewed with barley were
            # tagged), so for beer only the product's own gluten-free claim counts.
            is_gf = name_says_gf
        override = overrides.get(key)
        verdict = override["override"].strip().lower() if override else None
        if verdict in ("gf", "not_gf"):
            is_gf = verdict == "gf"
        size, size_unit = pack_size(latest["size_text"], latest["name"])
        if key in size_overrides:
            size, size_unit = size_overrides[key]
        excluded = exclusion(category, latest["name"], latest["alcohol_type"], latest["shelf"], latest.get("aisle"),
                             latest["brand"], size if size_unit == "g" else None)
        if verdict == "exclude":
            excluded = "excluded by hand: " + (override.get("reason") or "")
        elif verdict == "include":
            excluded = None          # a scope rule caught this product by mistake (checked by hand)

        listed = any(o["source"] == "listing" for _, o, _ in observations)
        asda_split = store == "asda" and len(signals & {"lifestyle_tag", "gf_sticker"}) == 1
        retailer_gf = bool(signals & GF_RULES[store])
        abv = ABV.search(latest["name"] or "") if category == "beer" else None
        brand_text = f"{latest['brand'] or ''} {latest['name'] or ''}"
        products.append({
            "product_key": key, "store_id": store, "retailer_product_id": key.split(":", 1)[1],
            "name": latest["name"], "brand": latest["brand"],
            "own_label": bool(re.search(OWN_LABEL[store], brand_text, re.I)),
            "category_id": category,
            "subtype": ("gnocchi" if "gnocchi" in (latest["name"] or "").lower()
                        else "legume pasta" if category == "pasta" and re.search(r"lentil|chickpea|pea\b|bean|edamame", latest["name"] or "", re.I)
                        else None),
            "pack_size": size, "pack_unit": size_unit,
            "abv": float(abv.group(1)) if abv else None,
            "is_gf": is_gf,
            "gf_evidence": ";".join(sorted(signals | ({"name"} if name_says_gf else set()))),
            "gf_override": override["reason"] if override else None,
            # flag for a hand check: name and status disagree, or Asda's two signals disagree.
            # Not flagged: products the retailer tags gluten-free that belong to a "Free From" range;
            # that group was checked by a random sample (15 products, no errors) instead.
            # Also not flagged: Asda's two signals disagreeing when the product itself claims gluten-free
            # (the claim decides), and beers the retailer tags without a claim (the beer rule decides).
            "gf_needs_check": (not override) and (not excluded)
                              and (name_says_gf != is_gf or (asda_split and not name_says_gf))
                              and not (is_gf and retailer_gf and FREE_FROM.search(brand_text))
                              and not (category == "beer" and not name_says_gf),
            "exclude_reason": excluded,
            "seen_in_listing": listed,
            "first_seen": min(d for d, _, _ in observations), "last_seen": date,
            "days_observed": len({d for d, _, _ in observations}),
        })
    by_key = {p["product_key"]: p for p in products}

    # ---- add per-kg / per-litre prices from our own pack sizes
    for row in prices.values():
        p = by_key[row["product_key"]]
        row["regular_price_per_std_unit"] = per_standard_unit(row["regular_price"], p["pack_size"], p["pack_unit"])
        row["offer_price_per_std_unit"] = per_standard_unit(row["offer_price"], p["pack_size"], p["pack_unit"])

    # ---- pairs: validate the hand-made list
    pairs = []
    if os.path.exists(PAIRS):
        with open(PAIRS, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                gf, std = by_key.get(r["gf_product_key"]), by_key.get(r["std_product_key"])
                problems = []
                if not gf: problems.append("gf product not found")
                elif not gf["is_gf"]: problems.append("gf product is not gluten-free")
                if not std: problems.append("standard product not found")
                elif std["is_gf"]: problems.append("standard product is gluten-free")
                if gf and gf["exclude_reason"]: problems.append(f"gf product excluded ({gf['exclude_reason']})")
                if std and std["exclude_reason"]: problems.append(f"standard product excluded ({std['exclude_reason']})")
                if gf and std and not (gf["pack_size"] and std["pack_size"]): problems.append("pack size missing (add to config/pack_size_overrides.csv)")
                if gf and std and gf["category_id"] != std["category_id"]: problems.append("different categories")
                if gf and std and gf["store_id"] != std["store_id"]: problems.append("different stores")
                pairs.append({**r, "valid": not problems, "problems": "; ".join(problems)})

    # ---- pair candidates: for each GF product, the 3 most similar standard products in the same store and category
    def clean(n):
        return re.sub(r"gluten[ -]?free|free from|\bgf\b", " ", (n or "").lower())
    candidates = []
    pool = defaultdict(list)
    for p in products:
        if not p["is_gf"] and not p["exclude_reason"] and p["seen_in_listing"]:
            pool[(p["store_id"], p["category_id"], p["subtype"])].append(p)
    for g in products:
        if not g["is_gf"] or g["exclude_reason"] or not g["seen_in_listing"]:
            continue
        scored = []
        for s in pool[(g["store_id"], g["category_id"], g["subtype"])]:
            score = difflib.SequenceMatcher(None, clean(g["name"]), clean(s["name"])).ratio()
            if g["brand"] and s["brand"] and g["brand"].lower() == s["brand"].lower():
                score += 0.3
            if g["own_label"] and s["own_label"]:
                score += 0.2
            if g["pack_size"] and s["pack_size"] and g["pack_unit"] == s["pack_unit"]:
                score -= min(abs(g["pack_size"] - s["pack_size"]) / max(g["pack_size"], s["pack_size"]), 1) * 0.2
            scored.append((score, s))
        for rank, (score, s) in enumerate(sorted(scored, key=lambda t: -t[0])[:3], 1):
            candidates.append({"gf_product_key": g["product_key"], "gf_name": g["name"], "rank": rank,
                               "std_product_key": s["product_key"], "std_name": s["name"],
                               "score": round(score, 3), "store_id": g["store_id"], "category_id": g["category_id"]})

    # ---- write
    print(f"Writing to {OUT_DIR}/")
    price_rows = sorted(prices.values(), key=lambda r: (r["date"], r["product_key"]))
    write_csv("prices.csv", price_rows, [
        "date", "product_key", "store_id", "regular_price", "offer_price", "on_offer",
        "regular_price_per_std_unit", "offer_price_per_std_unit",
        "regular_unit_price_retailer", "offer_unit_price_retailer", "unit_retailer", "source", "run"])
    write_csv("offers.csv", sorted(offers.values(), key=lambda r: (r["date"], r["product_key"])), [
        "date", "product_key", "store_id", "offer_text", "offer_type", "member_only", "offer_start", "offer_end"])
    write_csv("products.csv", sorted(products, key=lambda r: r["product_key"]), [
        "product_key", "store_id", "retailer_product_id", "name", "brand", "own_label", "category_id",
        "subtype", "pack_size", "pack_unit", "abv", "is_gf", "gf_evidence", "gf_override", "gf_needs_check",
        "exclude_reason", "seen_in_listing", "first_seen", "last_seen", "days_observed"])
    write_csv("stores.csv", STORES, ["store_id", "name", "gf_definition", "method"])
    write_csv("categories.csv", CATEGORIES, ["category_id", "name", "comparison_unit"])
    write_csv("pairs.csv", pairs, ["pair_id", "gf_product_key", "std_product_key", "match_basis", "notes",
                                   "valid", "problems"])
    write_csv("pair_candidates.csv", candidates, ["store_id", "category_id", "gf_product_key", "gf_name", "rank",
                                                  "std_product_key", "std_name", "score"])

    gf = Counter((p["store_id"], p["category_id"]) for p in products if p["is_gf"] and not p["exclude_reason"])
    print("\nGluten-free products (after exclusions) by store and category:")
    for (store, cat), n in sorted(gf.items()):
        print(f"  {store:11} {cat:9} {n}")
    print(f"Products needing a hand check (name and status, or Asda's two signals, disagree): "
          f"{sum(p['gf_needs_check'] for p in products)}")


if __name__ == "__main__":
    main()
