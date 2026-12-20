"""
BrandMeister talkgroup catalog loader.

No talkgroup list is included with the program. Names come from the user's own
'Talkgroups BrandMeister.csv' (columns Country, Talkgroup, Name) in the data
folder or, without one, from the BrandMeister API if a key is configured.
Each TG is sorted into one of the groups used for the hotspot zone picker.
"""

import csv

import httpx

from . import brandmeister
from .paths import DATA_DIR
_CSV_PATH = DATA_DIR / "Talkgroups BrandMeister.csv"

# Category → zone name used in the generated codeplug (≤16 chars)
CATEGORY_ZONE_NAMES: dict[str, str] = {
    "Wide Area":       "HS Wide Area",
    "US States":       "HS State TGs",
    "US Regional":     "HS Regional TGs",
    "Countries":       "HS Country TGs",
    "Language":        "HS Language TGs",
    "Activity":        "HS Activity TGs",
    "Special Interest":"HS SpcInt TGs",
    "Emcomm":          "HS Emcomm TGs",
    "Link":            "HS Link TGs",
}

# Display order for UI categories
CATEGORY_ORDER = [
    "Wide Area", "US States", "US Regional",
    "Countries", "Language", "Activity",
    "Special Interest", "Emcomm", "Link",
]

_EMCOMM = {'emcom', 'ares ', 'races', 'skywarn', 'hurricane', 'civil air patrol',
            'emergency management', 'dem ', 'fema', 'hmasn', 'cap ', 'cap-',
            'severe wx', 'wx net', 'wx tac', 'emrg'}
_ACTIVITY = {'sota', 'pota', 'jota', 'yota', 'amsat', 'wwyl', 'maritime',
              'aviation', 'eurao', 'reddit', 'podcast', 'cafe ', 'manna',
              'chowhound', 'lbgtq', 'wvnet', 'veteran', 'collegiate',
              'hamcation', 'amateur television', 'atv talk', 'ww radio',
              'goodwill', 'pota', 'sota', 'yota'}
_LINK = {'allstar', 'dvswitch', 'irlp', 'c4fm link', 'xrf', 'hoseline',
         'echolink', 'bridge', ' link '}
_LANGUAGE = {'german', 'english', 'spanish', 'portuguese', 'italian', 'dutch',
             'swedish', 'nordic', 'arabic', 'basque', 'francophonie', 'hellenic',
             'panhellenic', 'dach', 'greek', 'nordic', 'nordic chat',
             'worldwide maritime', 'wwyl'}
_WIDE_IDS = {91, 92, 93, 94, 95, 98, 901, 902, 903}


def _categorize(country: str, tg_id: int, name: str) -> str:
    nl = name.lower()

    if any(kw in nl for kw in _EMCOMM):
        return "Emcomm"
    if any(kw in nl for kw in _LINK):
        return "Link"
    if any(kw in nl for kw in _ACTIVITY):
        return "Activity"
    if any(kw in nl for kw in _LANGUAGE):
        return "Language"

    if country == "Global":
        return "Wide Area" if tg_id in _WIDE_IDS else "Special Interest"

    if country == "US":
        if 3101 <= tg_id <= 3156:
            return "US States"
        return "US Regional"

    if len(country) >= 2:
        return "Countries"

    return "Wide Area"


def _guess_country(tg_id: int) -> str:
    """The API gives no country. Talkgroup IDs mostly follow mobile country codes."""
    digits = str(tg_id)
    if tg_id not in _WIDE_IDS and 3 <= len(digits) <= 6:
        if 310 <= int(digits[:3]) <= 316 and len(digits) > 3:
            return "US"
        if 200 <= int(digits[:3]) < 800:
            return f"MCC {digits[:3]}"
    return "Global"


def _rows() -> list[tuple[str, int, str]]:
    """Return (country, talkgroup ID, name) for every known talkgroup."""
    if not _CSV_PATH.exists():
        try:
            names = brandmeister.get_all_talkgroups()
        except (httpx.HTTPError, ValueError, AttributeError) as e:
            print(f"[talkgroups] BrandMeister list unavailable: {type(e).__name__}")
            return []
        return [(_guess_country(i), i, n.strip()) for i, n in names.items() if n and n.strip()]
    rows = []
    with open(_CSV_PATH, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            name = (row.get("Name") or "").strip()
            try:
                tg_id = int(row.get("Talkgroup") or "")
            except ValueError:
                continue
            if name and tg_id:
                rows.append(((row.get("Country") or "").strip(), tg_id, name))
    return rows


def load_catalog() -> dict[str, list[dict]]:
    """
    Categorize all known BM talkgroups.

    Returns {category: [{"id": int, "name": str, "country": str}, ...]}
    sorted by name within each category, or {} when no list is available.
    """
    rows = _rows()
    if not rows:
        return {}
    catalog: dict[str, list[dict]] = {cat: [] for cat in CATEGORY_ORDER}
    for country, tg_id, name in rows:
        if tg_id == 4000:
            continue
        catalog.setdefault(_categorize(country, tg_id, name), []).append({
            "id": tg_id,
            "name": name,
            "country": country,
        })

    for cat in catalog:
        catalog[cat].sort(key=lambda x: (x["name"].casefold(), x["id"]))

    return catalog


def load_tg_names() -> dict[int, str]:
    """Return {tg_id: name} for all known TGs."""
    return {tg_id: name for _, tg_id, name in _rows()}
