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
import httpx

from . import keys

BM_API_BASE = "https://api.brandmeister.network/v2"
_TIMEOUT = 20.0
_USER_AGENT = "CodePluggerModified/1.0 (+https://github.com/Adarack/codeplugger-modified)"
_DEVICES_CACHE  = pathlib.Path.home() / ".config" / "dmr-codeplug-bm-devices.json"
_TALKGROUPS_CACHE = pathlib.Path.home() / ".config" / "dmr-codeplug-bm-talkgroups.json"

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


def build_repeater_index(devices: list[dict]) -> dict[str, list[dict]]:
    """
    Return callsign → [device records] for actual repeaters only (tx != rx).
    Hotspots (tx == rx) are excluded.
    """
    index: dict[str, list[dict]] = {}
    for d in devices:
        cs = (d.get("callsign") or "").upper().strip()
        if not cs:
            continue
        if d.get("tx", "") == d.get("rx", ""):
            continue  # simplex / hotspot
        index.setdefault(cs, []).append(d)
    return index


def is_on_brandmeister(callsign: str, index: dict[str, list[dict]]) -> bool:
    return callsign.upper() in index


def get_repeater_records(callsign: str, index: dict[str, list[dict]]) -> list[dict]:
    return index.get(callsign.upper(), [])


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

def get_device_talkgroups(device_id: int, api_key: str = "") -> list[dict]:
    """
    Fetch the static talkgroup configuration for a specific BM device.

    Returns list of {talkgroup: int, slot: int, repeaterid: int}; [] when BrandMeister has no such device.
    Other failures raise (httpx.HTTPError, ValueError), so the caller can say what went wrong.

    Endpoint: GET /v2/device/{id}/talkgroup/
    """
    api_key = api_key or _load_api_key()
    with httpx.Client(timeout=_TIMEOUT) as client:
        resp = client.get(f"{BM_API_BASE}/device/{device_id}/talkgroup/", headers=_headers(api_key))
    if resp.status_code == 404:
        return []
    resp.raise_for_status()
    return resp.json() or []
