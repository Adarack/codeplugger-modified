"""
DVRef (https://dvref.com/): talkgroups of DMR networks, and reflectors for other digital modes.

DVRef's data is published under Creative Commons Attribution 4.0, so one downloaded copy is kept and shared by
everyone using this app. Downloads still follow DVRef's acceptable use policy: only through its API, with the
user's own token, identified by this app's User-Agent, never following a redirect, and at most once a day.

DVRef is the fallback for talkgroup names: a network's own list (BrandMeister's, NEDECN's) comes first. The
reflector lists (YSF, P25, NXDN, M17) are kept for channels in other modes.

API: https://dvref.com/api/v2/ (OpenAPI at /api/v2/schema/). Its list answers are not described there, so the
reader accepts a list, or a dict holding one, and the raw answers are kept beside what was read from them.
"""

from time import monotonic as _monotonic, sleep as _sleep

import httpx

from .defaults import network_prefix

BASE = "https://dvref.com/api/v2"
USER_AGENT = "CodePluggerModified/1.0 (+https://github.com/Adarack/codeplugger-modified)"
CREDIT = "Reflector and talkgroup data provided by DVRef — https://dvref.com/"
# DVRef allows an account 60 requests an hour. One download stays well under that.
MAX_REQUESTS = 50
SPACING = 10.0  # seconds between requests: DVRef refuses bursts (429), as WPSD's spread-out polling avoids
ATTEMPT_GAP = 3600  # seconds between download attempts, failed ones included
REFLECTORS = {"ysf": "/ysf/reflectors/", "p25": "/p25/reflectors/", "nxdn": "/nxdn/reflectors/",
              "m17": "/mrefd/reflectors/"}
_LIST_KEYS = ("results", "networks", "reflectors", "talkgroups", "data", "items")


class DvrefError(Exception):
    """A problem worded for the user."""


class DvrefPause(Exception):
    """DVRef answered 429: too many requests. retry_after is its Retry-After header, as sent."""

    def __init__(self, retry_after: str):
        super().__init__("DVRef asked for a pause")
        self.retry_after = retry_after


def network_key(name: str) -> str:
    """
    How a DVRef network is matched to a repeater's network: by the label on talkgroup names (BM, DM, NE ...),
    or for a network without one by its whole name, so two unknown networks never share talkgroup names.
    """
    prefix = network_prefix(name)
    return prefix if prefix != "DMR" else " ".join((name or "").casefold().split())


def _items(payload) -> list:
    """
    The records in an answer: a list; the list a dict holds (under a known name, or its only list of records);
    or a dict of records keyed by their slug, each given that slug.
    """
    if isinstance(payload, list):
        return payload
    if not isinstance(payload, dict):
        return []
    for key in _LIST_KEYS:
        if isinstance(payload.get(key), (list, dict)) and (found := _items(payload[key])):
            return found
    lists = [v for v in payload.values() if isinstance(v, list) and v and all(isinstance(x, dict) for x in v)]
    if len(lists) == 1:
        return lists[0]
    records = {k: v for k, v in payload.items() if isinstance(v, dict)}
    if records and len(records) == len(payload):
        return [{"slug": k, **v} for k, v in records.items()]
    return []


def _talkgroups(payload) -> list[tuple[int, str]]:
    if isinstance(payload, dict) and payload and all(isinstance(v, str) for v in payload.values()):
        payload = [{"tg": k, "name": v} for k, v in payload.items()]  # {"91": "Worldwide"}
    out = []
    for t in _items(payload):
        if not isinstance(t, dict):
            continue
        try:
            number = int(t.get("tg", t.get("talkgroup", t.get("id"))))
        except (TypeError, ValueError):
            continue
        name = " ".join(str(t.get("name") or "").split())
        if 0 < number <= 16777215 and name:
            out.append((number, name))
    return out


class _Client:
    """DVRef's API with one token: spaced requests, a limit per download, no redirects."""

    def __init__(self, token: str, progress):
        self.token, self.progress, self.used, self._last = token, progress, 0, float("-inf")

    def get(self, path: str):
        if self.used >= MAX_REQUESTS:
            raise DvrefError(f"stopped after {MAX_REQUESTS} requests, to stay within DVRef's hourly limit")
        if (wait := self._last + SPACING - _monotonic()) > 0:
            _sleep(wait)
        self.used += 1
        self._last = _monotonic()
        # Redirects stay off, so the token can only ever reach dvref.com.
        with httpx.Client(timeout=30.0, follow_redirects=False) as client:
            resp = client.get(BASE + path, headers={"Authorization": f"Token {self.token}", "User-Agent": USER_AGENT,
                                                    "Accept": "application/json"})
        if resp.is_redirect:
            raise DvrefError("DVRef answered with a redirect, so the request was stopped")
        if resp.status_code == 429:  # however long DVRef asks for: 300 s, 600 s ...
            raise DvrefPause(resp.headers.get("Retry-After", ""))
        resp.raise_for_status()
        return resp.json()


def download(token: str, progress) -> dict:
    """
    DMR networks with their talkgroups, and the reflector lists. Returns
    {"networks": [{slug, name, url, sponsor, talkgroups: [(tg, name)]}], "reflectors": {kind: [...]},
     "raw": {path: answer}}.
    """
    if not token:
        raise DvrefError("Save your DVRef token first")
    api = _Client(token, progress)
    raw: dict = {}
    total = 1 + len(REFLECTORS)
    progress(0, total, "DMR networks")
    raw["/dmr/networks/"] = listed = api.get("/dmr/networks/")
    networks = []
    for n in _items(listed):
        if not isinstance(n, dict):
            continue
        name = " ".join(str(n.get("network") or n.get("name") or n.get("title") or "").split())
        slug = str(n.get("slug") or "").strip()
        if name:
            networks.append({"slug": slug, "name": name, "url": str(n.get("url") or ""),
                             "sponsor": str(n.get("sponsor") or ""), "talkgroups": _talkgroups(n.get("talkgroups"))})
    # Talkgroups the list did not include come from each network's own page
    missing = [n for n in networks if not n["talkgroups"] and n["slug"]]
    total += len(missing)
    for i, n in enumerate(missing, 1):
        progress(i, total, f"Talkgroups: {n['name']}")
        path = f"/dmr/networks/{n['slug']}/talkgroups/"
        raw[path] = answer = api.get(path)
        n["talkgroups"] = _talkgroups(answer)
    reflectors = {}
    for i, (kind, path) in enumerate(REFLECTORS.items(), len(missing) + 1):
        progress(i, total, f"{kind.upper()} reflectors")
        raw[path] = answer = api.get(path)
        reflectors[kind] = [r for r in _items(answer) if isinstance(r, dict)]
    progress(total, total, "Done")
    return {"networks": networks, "reflectors": reflectors, "raw": raw, "requests": api.used}


def summary(result: dict) -> str:
    groups = sum(len(n["talkgroups"]) for n in result["networks"])
    refl = ", ".join(f"{len(v)} {k.upper()}" for k, v in result["reflectors"].items())
    return f"{len(result['networks'])} DMR networks with {groups} talkgroups, and reflectors ({refl}) saved from DVRef."
