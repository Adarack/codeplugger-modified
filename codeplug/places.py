"""
Where things are: town locations, Maidenhead grid squares and distances.

Town locations come from the US Census Bureau's Gazetteer files, which are public
domain. They are downloaded once, on first use, and kept as a small table in the
data folder. No repeater data is involved.
"""

import csv
import io
import json
import math
import re
import threading
import zipfile

import httpx

from .builder import _STATE_ABBREV
from .paths import DATA_DIR

_BASE = "https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2024_Gazetteer"
SOURCES = (("place", f"{_BASE}/2024_Gaz_place_national.zip"),      # cities, villages, CDPs
           ("cousub", f"{_BASE}/2024_Gaz_cousubs_national.zip"))   # New England towns, townships
TABLE_PATH = DATA_DIR / "us-places.json"
_USER_AGENT = "CodePluggerModified/1.0 (+https://github.com/Adarack/codeplugger-modified)"
_MAX_BYTES = 20 * 1024 * 1024
_ABBREV = {**{v: v for v in _STATE_ABBREV.values()}, **{k.upper(): v for k, v in _STATE_ABBREV.items()}}
_table: dict | None = None
_lock = threading.Lock()


class PlacesError(Exception):
    """Worded for the user."""


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------

_KIND = re.compile(r"\s+(city and borough|consolidated government|metropolitan government|unified government|"
                   r"urban county|city|town|township|village|borough|cdp|plantation|gore|grant|location|purchase|"
                   r"reservation|municipality|unorganized territory)\b.*$", re.I)
_WORDS = {"saint": "st", "sainte": "ste", "mount": "mt", "mountain": "mtn", "fort": "ft", "north": "n",
          "south": "s", "east": "e", "west": "w", "port": "pt"}


def name_key(name: str) -> str:
    """"Boxford town" and "BOXFORD" give the same key; so do "Mount Kisco" and "Mt. Kisco"."""
    text = re.sub(r"\(.*?\)", "", (name or "").lower().replace("&", " and "))
    text = re.sub(r"[^a-z0-9 ]+", " ", _KIND.sub("", text))
    return " ".join(_WORDS.get(w, w) for w in text.split())


# Neighbourhoods the Census does not list, placed at their city's centre.
_NEIGHBOURHOODS = {
    "NY": {"new york": ("astoria", "bayside", "briarwood", "bronx", "brooklyn", "far rockaway", "flushing", "forest hills",
                        "glen oaks", "harlem", "jamaica", "manhattan", "newyork", "nyc", "queens", "rego park",
                        "rockaway park", "rosedale", "staten island", "whitestone")},
    "MA": {"boston": ("dorchester", "roxbury", "jamaica plain", "west roxbury", "hyde park", "brighton", "allston",
                      "charlestown", "east boston", "south boston", "mattapan", "roslindale")},
}
_VILLAGE = re.compile(r"^(?:n|s|e|w|center|centre|upper|lower)\s+(.+)$|^(.+?)\s+(?:center|centre|ctr|village|vlg)$")


def _candidates(city: str, code: str = "") -> list[str]:
    """
    Keys to try for a repeater's town, best first. Listings often add a site ("Bow - Bow Bog Hill"),
    or name a village instead of the town it is in ("East Hartland" is in Hartland).
    """
    keys = []
    for part in [p for p in re.split(r"\s+-\s+|,|/|\(", city or "") if p.strip()][:2]:
        key = name_key(part)
        if not key:
            continue
        keys += [key, key + "ugh"] if key.endswith("boro") else [key]  # Southboro, Southborough
        for name, parts in _NEIGHBOURHOODS.get(code, {}).items():
            if any(key == n or key.startswith(n + " ") for n in parts):
                keys.append(name)
        if village := _VILLAGE.match(key):
            keys.append(village.group(1) or village.group(2))
    return keys


def state_code(state: str) -> str:
    return _ABBREV.get((state or "").strip().upper(), "")


# ---------------------------------------------------------------------------
# The town table
# ---------------------------------------------------------------------------

def parse_gazetteer(raw: bytes, kind: str, table: dict) -> None:
    """Add one Census Gazetteer zip to table, as {"MA|boxford": [lat, lon]}."""
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        text = io.TextIOWrapper(z.open(z.namelist()[0]), encoding="latin-1")
        rows = csv.reader(text, delimiter="\t")
        header = [h.strip() for h in next(rows)]
        usps, name, lat, lon = (header.index(h) for h in ("USPS", "NAME", "INTPTLAT", "INTPTLONG"))
        for row in rows:
            if len(row) <= lon or row[name].endswith(" CCD"):
                continue
            key = f"{row[usps]}|{name_key(row[name])}"
            if key.endswith("|") or (kind != "place" and key in table):  # a city wins over a town of the same name
                continue
            table[key] = [round(float(row[lat]), 4), round(float(row[lon].strip()), 4)]


def _download() -> dict:
    table: dict = {}
    with httpx.Client(timeout=60.0, follow_redirects=False, headers={"User-Agent": _USER_AGENT}) as client:
        for kind, url in SOURCES:
            resp = client.get(url)
            resp.raise_for_status()
            if len(resp.content) > _MAX_BYTES:
                raise ValueError(f"{url.rsplit('/', 1)[-1]} is larger than {_MAX_BYTES // (1024 * 1024)} MB")
            parse_gazetteer(resp.content, kind, table)
    if len(table) < 1000:
        raise ValueError(f"only {len(table)} towns were found, too few for the Census lists")
    return table


def _load() -> dict:
    global _table
    with _lock:
        if _table is None:
            try:
                _table = json.loads(TABLE_PATH.read_text())
            except (OSError, ValueError):
                try:
                    table = _download()
                except (httpx.HTTPError, OSError, ValueError, KeyError, zipfile.BadZipFile) as e:
                    from .fetchers import explain
                    why = explain("census.gov", e) if isinstance(e, httpx.HTTPError) else f"{type(e).__name__}: {e}."
                    raise PlacesError(f"Could not download town locations from census.gov. {why} Try again later.") from e
                TABLE_PATH.parent.mkdir(parents=True, exist_ok=True)
                partial = TABLE_PATH.with_suffix(".part")
                partial.write_text(json.dumps(table, separators=(",", ":")))
                partial.replace(TABLE_PATH)
                _table = table
        return _table


def locate(city: str, state: str) -> tuple[float, float] | None:
    """Centre of a US town, or None if it is not in the Census lists."""
    code = state_code(state)
    if not code:
        return None
    table = _load()
    for key in _candidates(city, code):
        if f"{code}|{key}" in table:
            return tuple(table[f"{code}|{key}"])
    return None


# ---------------------------------------------------------------------------
# Grid squares, the user's location and distances
# ---------------------------------------------------------------------------

_GRID = re.compile(r"[A-R]{2}[0-9]{2}([A-X]{2})?", re.I)


def grid_centre(grid: str) -> tuple[float, float] | None:
    """Centre of a Maidenhead grid square such as FN42 or FN42ip."""
    grid = grid.strip()
    if not _GRID.fullmatch(grid):
        return None
    g = grid[:2].upper() + grid[2:4] + grid[4:].lower()
    lon = (ord(g[0]) - 65) * 20 - 180 + int(g[2]) * 2
    lat = (ord(g[1]) - 65) * 10 - 90 + int(g[3])
    if len(g) == 6:
        return round(lat + (ord(g[5]) - 97 + 0.5) / 24, 4), round(lon + (ord(g[4]) - 97 + 0.5) / 12, 4)
    return lat + 0.5, lon + 1.0


def find_origin(text: str) -> tuple[float, float]:
    """The point distances are measured from: "Town, State", "Town, ST" or a grid square."""
    text = (text or "").strip()
    if found := grid_centre(text):
        return found
    town, _, state = text.rpartition(",")
    if not town.strip() or not state_code(state):
        raise ValueError(f'"{text}" is not a town and state such as "Boxford, MA", or a grid square such as "FN42".')
    found = locate(town, state)
    if not found:
        raise ValueError(f'"{text}" is not in the Census list of towns. Try a nearby town or your grid square.')
    return found


def miles(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Great-circle distance."""
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 3958.8 * 2 * math.asin(math.sqrt(h))


def coordinates(lat, lon) -> tuple[float, float] | None:
    """A repeater's own coordinates, if a list gave usable ones."""
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
        return None
    return round(lat, 5), round(lon, 5)
