"""
BrandMeister API client.

Used to verify which repeaters are actually registered on the BrandMeister
network, since RadioID.net's ipsc_network field is self-reported and often
incorrect. Also provides the official BM talkgroup name catalog.

Both device list and talkgroup list are cached indefinitely locally.
Use --refresh-bm to force a fresh download.
"""

import json
import pathlib
import re
import time
import httpx

from . import keys

BM_API_BASE = "https://api.brandmeister.network/v2"
_TIMEOUT = 20.0
_USER_AGENT = "CodePluggerModified/1.0 (+https://github.com/Adarack/codeplugger-modified)"
_DEVICES_CACHE  = pathlib.Path.home() / ".config" / "dmr-codeplug-bm-devices.json"
_TALKGROUPS_CACHE = pathlib.Path.home() / ".config" / "dmr-codeplug-bm-talkgroups.json"
_DEVICE_TGS_CACHE = pathlib.Path.home() / ".config" / "dmr-codeplug-bm-device-talkgroups.json"
DEVICE_TGS_MAX_AGE = 24 * 3600   # a repeater's static talkgroups are asked again at most once a day
_DEVICE_GAP = 0.5                # seconds between live device requests, to go easy on BrandMeister
_last_device_request = float("-inf")

# BM device status values
STATUS_LINKED = 3   # Both Slots Linked — active repeater
STATUS_DMO    = 4   # Direct Mode / simplex — hotspot or offline


# ---------------------------------------------------------------------------
# Config / auth
# ---------------------------------------------------------------------------

def _load_api_key() -> str:
    return keys.get("brandmeister")


def _headers(api_key: str) -> dict:
    """The lists used here are public, so the key is optional."""
    headers = {"Accept": "application/json", "User-Agent": _USER_AGENT}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


# ---------------------------------------------------------------------------
# Device (repeater / hotspot) list
# ---------------------------------------------------------------------------

def _fetch_all_devices(api_key: str) -> list[dict]:
    with httpx.Client(timeout=_TIMEOUT) as client:
        resp = client.get(f"{BM_API_BASE}/device/", headers=_headers(api_key))
    resp.raise_for_status()
    return resp.json()


def get_all_devices(api_key: str = "", force_refresh: bool = False) -> list[dict]:
    """
    Return all BM devices, loading from cache unless force_refresh=True.

    Without a key or a saved copy this returns [] instead of going online:
    the user starts that download themselves (force_refresh).
    """
    if not force_refresh and _DEVICES_CACHE.exists():
        try:
            return json.loads(_DEVICES_CACHE.read_text())["devices"]
        except (OSError, ValueError, KeyError, TypeError) as e:
            print(f"[brandmeister] The saved device list {_DEVICES_CACHE} can't be read ({type(e).__name__}: {e}); "
                  "it is downloaded again if a key is saved.")
    api_key = api_key or _load_api_key()
    if not api_key and not force_refresh:
        return []
    devices = _fetch_all_devices(api_key)
    _DEVICES_CACHE.parent.mkdir(parents=True, exist_ok=True)
    _DEVICES_CACHE.write_text(json.dumps({"devices": devices}))
    return devices


def base_callsign(name: str) -> str:
    """The callsign at the start of a device name: BrandMeister has names such as "W1HDN Torrington"."""
    return re.split(r"[\s/,;()\-]+", (name or "").strip().upper(), maxsplit=1)[0]


def is_us_repeater_id(device_id) -> bool:
    """
    BrandMeister gives repeaters 6-digit IDs starting with the country code (310-316 in the US); hotspots use a
    7-digit DMR ID or 9 digits. Split-frequency hotspots look like repeaters otherwise.
    """
    text = str(device_id or "")
    return len(text) == 6 and text.isdigit() and 310 <= int(text[:3]) <= 316


def build_repeater_index(devices: list[dict]) -> dict[str, list[dict]]:
    """
    Return callsign → [device records] for actual repeaters only (tx != rx).
    Hotspots (tx == rx) are excluded. The key is the callsign alone, without the town some names carry.
    """
    index: dict[str, list[dict]] = {}
    for d in devices:
        cs = base_callsign(d.get("callsign") or "")
        if not cs:
            continue
        if d.get("tx", "") == d.get("rx", ""):
            continue  # simplex / hotspot
        index.setdefault(cs, []).append(d)
    return index


def is_on_brandmeister(callsign: str, index: dict[str, list[dict]]) -> bool:
    return base_callsign(callsign) in index


def get_repeater_records(callsign: str, index: dict[str, list[dict]]) -> list[dict]:
    return index.get(base_callsign(callsign), [])


_STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California", "CO": "Colorado",
    "CT": "Connecticut", "DE": "Delaware", "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho",
    "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana",
    "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota",
    "MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York", "NC": "North Carolina",
    "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania",
    "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas",
    "UT": "Utah", "VT": "Vermont", "VA": "Virginia", "WA": "Washington", "WV": "West Virginia",
    "WI": "Wisconsin", "WY": "Wyoming", "DC": "District of Columbia",
}
_STATE_NAMES = {v.casefold(): v for v in _STATES.values()}


def place_of(device: dict) -> tuple[str, str] | None:
    """
    (town, US state) from a device's city, such as "Vernon,CT" or "Torrington, Connecticut, USA". None when no US
    state can be read from it: the sysop types this field, so many can't be placed.
    """
    parts = [p.strip() for p in str(device.get("city") or "").split(",") if p.strip()]
    while parts and parts[-1].casefold().strip(".") in ("usa", "us", "united states", "united states of america"):
        parts.pop()
    if len(parts) < 2:
        return None
    last = parts[-1]
    state = _STATES.get(last.upper().strip(".")) or _STATE_NAMES.get(last.casefold())
    if not state:
        return None
    town = " ".join(parts[0].split())
    return (town.title() if town.isupper() or town.islower() else town), state


def coordinates(device: dict) -> tuple[float | None, float | None]:
    """The device's coordinates; BrandMeister's placeholder 50, -3 (and 0, 0) means none were set."""
    try:
        lat, lon = float(device.get("lat")), float(device.get("lng"))
    except (TypeError, ValueError):
        return None, None
    if (round(lat), round(lon)) in ((50, -3), (0, 0)) or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None, None
    return lat, lon


# ---------------------------------------------------------------------------
# Talkgroup catalog
# ---------------------------------------------------------------------------

def _fetch_all_talkgroups(api_key: str) -> dict[int, str]:
    """Return {tg_id: name} from the BM talkgroup catalog."""
    with httpx.Client(timeout=_TIMEOUT) as client:
        resp = client.get(f"{BM_API_BASE}/talkgroup/", headers=_headers(api_key))
    resp.raise_for_status()
    raw = resp.json()  # {str(id): name}
    return {int(k): v for k, v in raw.items()}


def get_all_talkgroups(api_key: str = "", force_refresh: bool = False) -> dict[int, str]:
    """
    Return the BM talkgroup catalog as {tg_id (int): name (str)}.
    Cached indefinitely; use force_refresh=True to re-download. As with the
    device list, nothing is downloaded without a key unless the user asks.
    """
    if not force_refresh and _TALKGROUPS_CACHE.exists():
        try:
            raw = json.loads(_TALKGROUPS_CACHE.read_text())
            return {int(k): v for k, v in raw.items()}
        except (OSError, ValueError, AttributeError, TypeError) as e:
            print(f"[brandmeister] The saved talkgroup list {_TALKGROUPS_CACHE} can't be read ({type(e).__name__}: {e}); "
                  "it is downloaded again if a key is saved.")
    api_key = api_key or _load_api_key()
    if not api_key and not force_refresh:
        return {}
    tgs = _fetch_all_talkgroups(api_key)
    _TALKGROUPS_CACHE.parent.mkdir(parents=True, exist_ok=True)
    _TALKGROUPS_CACHE.write_text(json.dumps({str(k): v for k, v in tgs.items()}))
    return tgs


def tg_name(tg_id: int, catalog: dict[int, str]) -> str:
    """Return the official BM name for a talkgroup ID, or empty string if unknown."""
    return catalog.get(tg_id, "")


# ---------------------------------------------------------------------------
# Per-device static talkgroup configuration
# ---------------------------------------------------------------------------

def _freq(value) -> float | None:
    try:
        return round(float(str(value).strip()), 4)
    except (TypeError, ValueError):
        return None


def devices_for(callsign: str, rx_freq: float, index: dict[str, list[dict]]) -> list[dict]:
    """
    The BrandMeister devices that are this repeater: same callsign, and the device's output frequency is the
    repeater's. One callsign can run several repeaters, so a device on another frequency isn't this one. A device
    without a readable frequency matches by callsign alone.
    """
    want = round(rx_freq, 4)
    found = []
    for d in get_repeater_records(callsign, index):
        tx = _freq(d.get("tx"))
        if tx is None or abs(tx - want) < 0.0006:
            found.append(d)
    return found


def _read_device_cache() -> dict:
    if not _DEVICE_TGS_CACHE.exists():
        return {}
    try:
        found = json.loads(_DEVICE_TGS_CACHE.read_text())
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError) as e:
        print(f"[brandmeister] The saved device talkgroups {_DEVICE_TGS_CACHE} can't be read "
              f"({type(e).__name__}: {e}); they will be asked again.")
        return {}


def _save_device_cache(cache: dict) -> None:
    try:
        _DEVICE_TGS_CACHE.parent.mkdir(parents=True, exist_ok=True)
        _DEVICE_TGS_CACHE.write_text(json.dumps(cache))
    except OSError as e:
        print(f"[brandmeister] The device talkgroups couldn't be saved to {_DEVICE_TGS_CACHE} "
              f"({type(e).__name__}: {e}); they will be asked again next time.")


def cached_device_talkgroups(device_id: int, max_age: float = DEVICE_TGS_MAX_AGE) -> list[dict] | None:
    """A device's talkgroups as saved less than a day ago, or None; never asks BrandMeister."""
    saved = _read_device_cache().get(str(device_id))
    if isinstance(saved, dict) and time.time() - saved.get("at", 0) < max_age and isinstance(saved.get("tgs"), list):
        return saved["tgs"]
    return None


def get_device_talkgroups(device_id: int, api_key: str = "", max_age: float = DEVICE_TGS_MAX_AGE) -> list[dict]:
    """
    Fetch the static talkgroup configuration for a specific BM device.

    Returns list of {talkgroup: int, slot: int, repeaterid: int}; [] when BrandMeister has no such device.
    Other failures raise (httpx.HTTPError, ValueError), so the caller can say what went wrong.
    An answer is kept for a day, so making codeplugs again doesn't ask BrandMeister again.

    Endpoint: GET /v2/device/{id}/talkgroup/
    """
    global _last_device_request
    if (saved := cached_device_talkgroups(device_id, max_age)) is not None:
        return saved
    api_key = api_key or _load_api_key()
    if (wait := _last_device_request + _DEVICE_GAP - time.monotonic()) > 0:
        time.sleep(wait)
    try:
        with httpx.Client(timeout=_TIMEOUT) as client:
            resp = client.get(f"{BM_API_BASE}/device/{device_id}/talkgroup/", headers=_headers(api_key))
    finally:
        _last_device_request = time.monotonic()
    if resp.status_code == 404:
        tgs = []
    else:
        resp.raise_for_status()
        tgs = resp.json() or []
        if not isinstance(tgs, list):
            raise ValueError(f"BrandMeister's talkgroups for device {device_id} aren't a list")
    cache = _read_device_cache()
    cache[str(device_id)] = {"at": time.time(), "tgs": tgs}
    _save_device_cache(cache)
    return tgs
