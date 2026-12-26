"""
Talkgroup lists of DMR networks besides BrandMeister, for hotspot zones: TGIF's and SystemX's (from FreeSTAR).

Both lists are public and need no key, so one copy is shared by everyone and downloaded at most once a day.
A hotspot running WPSD or Pi-Star reaches these networks through DMRGateway, which picks the network by a
leading digit: TGIF talkgroup 31665 is dialled as 5031665 when TGIF is network 5 (WPSD's usual plan).
"""

import csv
import io

import httpx

USER_AGENT = "CodePlugger-Modified/1.0 (+https://github.com/Adarack/codeplugger-modified)"
TIMEOUT = 30.0

TGIF_URL = "https://api.tgif.network/dmr/talkgroups/csv"
FREESTAR_URL = "https://api.freestar.network/v2/directory"

# The networks, as the page and the codeplug name them. prefix: the digit WPSD's dial plan puts in front.
NETWORKS = {
    "tgif": {"label": "TGIF", "short": "TGIF", "prefix": 5, "site": "TGIF Network",
             "url": "https://tgif.network/talkgroups.php"},
    "systemx": {"label": "SystemX", "short": "SX", "prefix": 4, "site": "FreeSTAR",
                "url": "https://freestar.network/services/"},
}
DOWNLOAD_OF = {"tgif": "tgif", "systemx": "freestar"}  # which download fills each network's list
MAX_DIALLED = 999_999  # DMRGateway's rewrite reaches talkgroups 1 to 999999 behind a prefix digit
DISCONNECT = 4000      # unlinks dynamic talkgroups on both networks
MAX_NAME = 60


class NetworkListError(Exception):
    """A list that could not be read, worded for the user."""


def _get(url: str, headers: dict | None = None) -> httpx.Response:
    return httpx.get(url, headers={"User-Agent": USER_AGENT, **(headers or {})}, timeout=TIMEOUT,
                     follow_redirects=True)


def _clean(name) -> str:
    return " ".join(str(name or "").split())[:MAX_NAME]


def parse_tgif(text: str) -> list[list]:
    """TGIF's CSV (TG Number, TG Name) as [[number, name], ...], numbers first to last, each once."""
    out: dict[int, str] = {}
    for row in csv.DictReader(io.StringIO(text.lstrip("\ufeff"))):
        number = str(row.get("TG Number") or "").strip()
        if number.isdigit() and int(number) > 0:
            out.setdefault(int(number), _clean(row.get("TG Name")) or number)
    if not out:
        raise NetworkListError("TGIF sent no talkgroups this app could read. Nothing was changed.")
    return [[n, out[n]] for n in sorted(out)]


def download_tgif() -> list[list]:
    resp = _get(TGIF_URL)
    resp.raise_for_status()
    return parse_tgif(resp.text)


# FreeSTAR's other modes, as the reflector tabs name them
_FREESTAR_KINDS = {"nxdn": "nxdn", "p25": "p25", "ysf": "ysf", "m17": "m17"}


def parse_freestar(directory: dict) -> dict:
    """
    FreeSTAR's directory: SystemX DMR talkgroups as [[number, name], ...], and its NXDN, P25, YSF and M17
    destinations in the reflector lists' shape (designator, name, country, sponsor, description).
    """
    if not isinstance(directory, dict) or not isinstance(directory.get("destinations"), list):
        raise NetworkListError("FreeSTAR sent a directory this app could not read. Nothing was changed.")
    groups: dict[int, str] = {}
    reflectors: dict[str, list] = {}
    for d in directory["destinations"]:
        if not isinstance(d, dict):
            continue
        mode, key = str(d.get("mode") or "").lower(), str(d.get("key") or "").strip()
        if mode == "dmr" and d.get("kind") == "talkgroup" and key.isdigit() and int(key) > 0:
            groups.setdefault(int(key), _clean(d.get("name")) or key)
        elif (kind := _FREESTAR_KINDS.get(mode)) and key:
            where = str(d.get("hostname") or "").strip()
            reflectors.setdefault(kind, []).append({
                "designator": key, "name": _clean(d.get("name")) or key, "country": "", "sponsor": "FreeSTAR",
                "description": f"FreeSTAR {mode.upper()} {d.get('kind') or ''}" + (f" on {where}" if where else "")})
    if not groups:
        raise NetworkListError("FreeSTAR sent no SystemX talkgroups this app could read. Nothing was changed.")
    return {"talkgroups": [[n, groups[n]] for n in sorted(groups)], "reflectors": reflectors,
            "revision": str(directory.get("revision") or "")}


def download_freestar(etag: str = "") -> tuple[dict | None, str]:
    """
    FreeSTAR's directory and its ETag. FreeSTAR asks clients to send the last ETag: an answer of 304 means
    nothing changed (and costs no request from its hourly budget); then the result is None.
    """
    resp = _get(FREESTAR_URL, {"If-None-Match": etag} if etag else None)
    if resp.status_code == 304:
        return None, etag
    resp.raise_for_status()
    try:
        directory = resp.json()
    except ValueError:
        raise NetworkListError("FreeSTAR sent a directory this app could not read. Nothing was changed.")
    return parse_freestar(directory), resp.headers.get("ETag", "")


def dialled(network: str, number: int, prefix: int | None) -> int | None:
    """The number a radio dials through the hotspot, or None if the dial plan can't reach it."""
    if prefix is None:
        return number
    if not 1 <= number <= MAX_DIALLED:
        return None
    return prefix * 1_000_000 + number

