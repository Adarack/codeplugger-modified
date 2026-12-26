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

import re
from time import monotonic as _monotonic, sleep as _sleep

import httpx

from .defaults import network_prefix

BASE = "https://dvref.com/api/v2"
USER_AGENT = "CodePluggerModified/1.0 (+https://github.com/Adarack/codeplugger-modified)"
CREDIT = "Reflector and talkgroup data provided by DVRef — https://dvref.com/"
# DVRef allows an account 60 requests an hour, and has no endpoint with every network's talkgroups, so a
# download is spread over attempts an hour apart: each keeps what it got, and the next goes on from there.
MAX_REQUESTS = 50
# Networks whose talkgroups come from the network itself, never from DVRef
DIRECT = {"BM", "NE"}
SPACING = 10.0  # seconds between requests: DVRef refuses bursts (429), as WPSD's spread-out polling avoids
ATTEMPT_GAP = 3600  # seconds between download attempts, failed ones included
REFLECTORS = {"ysf": "/ysf/reflectors/", "p25": "/p25/reflectors/", "nxdn": "/nxdn/reflectors/",
              "m17": "/mrefd/reflectors/"}
# URFD multimode reflectors: a reference list only (modules, their modes, descriptions). DVRef doesn't say what to dial
# to reach a module, so they never become channels.
URFD = "/urfd/reflectors/?include_description=true"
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
    or for a network without one by its whole name, so two unknown networks never share talkgroup names. Case,
    punctuation and a closing "network" or "net" are ignored: DVRef's "TGIF Network" is a repeater's "TGIF",
    "CAN_TRBO" is "CAN-TRBO", and "DMR+" is "DMR-Plus".
    """
    prefix = network_prefix(name)
    if prefix != "DMR":
        return prefix
    plain = re.sub(r"[^a-z0-9]+", " ", (name or "").casefold().replace("+", " plus "))
    plain = re.sub(r"(?: (?:network|net))+$", "", " " + " ".join(plain.split())).strip()
    return plain.replace(" ", "") or " ".join((name or "").casefold().split())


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


def _find(payload, key: str, depth: int = 4):
    """The first value under `key` in nested dicts, such as {"data": {"network": {"talkgroups": [...]}}}."""
    if not isinstance(payload, dict) or depth < 0:
        return None
    if key in payload:
        return payload[key]
    for value in payload.values():
        if (found := _find(value, key, depth - 1)) is not None:
            return found
    return None


def _talkgroups(payload) -> list[tuple[int, str]]:
    if isinstance(payload, dict) and (inner := _find(payload, "talkgroups")) is not None:
        payload = inner  # DVRef: {"status": ..., "data": {"network": {"network": name, "talkgroups": [...]}}}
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


def download(token: str, progress, done: set | frozenset = frozenset(), first: set | frozenset = frozenset()) -> dict:
    """
    DMR networks with their talkgroups, and the reflector lists. `done` holds the slugs whose talkgroups are already
    saved from this round; `first` the network keys of the user's repeaters, fetched before the others. Networks with
    their own source (DIRECT) are skipped. Stops before the request limit, keeping what it got. Returns
    {"networks": [{slug, name, url, sponsor, talkgroups: [(tg, name)] or None if not fetched}],
     "fetched": [slugs fetched now], "left": n still to fetch, "reflectors": {kind: [...]}, "raw": {path: answer}}.
    """
    if not token:
        raise DvrefError("Save your DVRef token first")
    api = _Client(token, progress)
    raw: dict = {}
    total = 2 + len(REFLECTORS)
    progress(0, total, "DMR networks")
    raw["/dmr/networks/"] = listed = api.get("/dmr/networks/")
    networks = []
    for n in _items(listed):
        if not isinstance(n, dict):
            continue
        name = " ".join(str(n.get("network") or n.get("name") or n.get("title") or "").split())
        slug = str(n.get("slug") or "").strip()
        if name:
            listed_groups = _talkgroups(n.get("talkgroups"))
            networks.append({"slug": slug, "name": name, "url": str(n.get("url") or ""),
                             "sponsor": str(n.get("sponsor") or ""), "talkgroups": listed_groups or None})
    # The reflector lists first, so every attempt saves them
    reflectors = {}
    for i, (kind, path) in enumerate(REFLECTORS.items(), 1):
        progress(i, total, f"{kind.upper()} reflectors")
        raw[path] = answer = api.get(path)
        reflectors[kind] = [r for r in _items(answer) if isinstance(r, dict)]
    progress(len(REFLECTORS) + 1, total, "URFD reflectors")
    try:  # only a reference list: if DVRef won't send it, the rest of the download goes on
        raw[URFD] = answer = api.get(URFD)
        urfd = [r for r in _items(answer) if isinstance(r, dict)]
    except httpx.HTTPStatusError as e:
        urfd, urfd_problem = None, f"answered with HTTP {e.response.status_code}"
    except (httpx.HTTPError, ValueError):
        urfd, urfd_problem = None, "could not be reached or sent data this app could not read"
    # Talkgroups the list did not include come from each network's own page: the user's networks first
    missing = [n for n in networks if n["talkgroups"] is None and n["slug"] and n["slug"] not in done
               and network_key(n["name"]) not in DIRECT]
    missing.sort(key=lambda n: (network_key(n["name"]) not in first, n["name"].casefold()))
    room = max(0, MAX_REQUESTS - api.used)
    now, later = missing[:room], missing[room:]
    total += len(now)
    fetched, no_page, stopped = [], [], None
    for i, n in enumerate(now, len(REFLECTORS) + 2):
        progress(i, total, f"Talkgroups: {n['name']}")
        path = f"/dmr/networks/{n['slug']}/talkgroups/"
        try:
            raw[path] = answer = api.get(path)
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:  # DVRef lists the network but has no talkgroup page for it
                n["talkgroups"] = []
                no_page.append(n["name"])
                fetched.append(n["slug"])
                continue
            stopped = (n["name"], f"answered with HTTP {e.response.status_code}")
        except (httpx.HTTPError, ValueError):
            stopped = (n["name"], "could not be reached or sent data this app could not read")
        if stopped:  # keep what was downloaded; the rest are tried next time
            later = now[now.index(n):] + later
            break
        n["talkgroups"] = _talkgroups(answer)
        fetched.append(n["slug"])
    progress(total, total, "Done")
    out = {"networks": networks, "fetched": fetched, "left": len(later), "reflectors": reflectors, "urfd": urfd,
           "raw": raw, "requests": api.used, "no_page": no_page}
    if stopped:
        out["stopped"] = {"network": stopped[0], "problem": stopped[1]}
    if urfd is None:
        out["urfd_problem"] = urfd_problem
    return out


def _text(value, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def urfd_reference(rows: list) -> list[dict]:
    """DVRef's URFD reflectors as the page shows them: who, where, the dashboard and each module's mode."""
    out = []
    for r in rows or []:
        if not isinstance(r, dict) or not _text(r.get("designator"), 20):
            continue
        url = _text(r.get("url"), 200)
        modules = []
        for m in r.get("modules") or []:
            if isinstance(m, dict) and _text(m.get("module"), 1).isalpha():
                modules.append({"module": _text(m.get("module"), 1).upper(), "mode": _text(m.get("mode"), 30),
                                "description": _text(m.get("description"), 120), "transcode": m.get("transcode") is True})
        out.append({"designator": _text(r.get("designator"), 20), "name": _text(r.get("name"), 80),
                    "country": _text(r.get("country"), 40), "sponsor": _text(r.get("sponsor"), 80),
                    "description": _text(r.get("description"), 300),
                    "url": url if url.lower().startswith(("https://", "http://")) else "",
                    "modes": [_text(x, 30) for x in (r.get("enabled_modes") or []) if isinstance(x, str)][:12],
                    "modules": sorted(modules, key=lambda m: m["module"])})
    return sorted(out, key=lambda r: r["designator"])


def read_saved(networks: list[dict], raw: dict) -> list[dict]:
    """The networks with talkgroups read again from saved answers, for when the reader was fixed after a download."""
    out = []
    for n in networks:
        answer = raw.get(f"/dmr/networks/{n.get('slug')}/talkgroups/")
        out.append({**n, "talkgroups": _talkgroups(answer) if answer is not None else None})
    return out


def _count(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def summary(result: dict, saved_networks: int, saved_groups: int) -> str:
    refl = ", ".join(f"{len(v)} {k.upper()}" for k, v in result["reflectors"].items())
    if result.get("urfd") is not None:
        refl += f", {len(urfd_reference(result['urfd']))} URFD for reference"
    text = (f"DVRef: talkgroups of {_count(len(result['fetched']), 'network')} downloaded now. Saved: "
            f"{_count(saved_groups, 'talkgroup')} of {_count(saved_networks, 'network')}, and reflectors ({refl}).")
    if result.get("urfd_problem"):
        text += f" The URFD reference list wasn't updated: DVRef {result['urfd_problem']}."
    if no_page := result.get("no_page"):
        names = ", ".join(no_page[:6]) + ("…" if len(no_page) > 6 else "")
        text += (f" DVRef has no talkgroup page for {_count(len(no_page), 'network')} it lists ({names}), "
                 f"so {'it was' if len(no_page) == 1 else 'they were'} skipped.")
    if stopped := result.get("stopped"):
        text += (f" Talkgroups stopped at {stopped['network']}: DVRef {stopped['problem']}. "
                 f"{_count(result['left'], 'network')} left")
    elif result["left"]:
        text += f" {_count(result['left'], 'network')} left, to stay within DVRef's hourly limit"
    return text
