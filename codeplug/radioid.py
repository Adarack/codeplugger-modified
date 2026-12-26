"""
RadioID.net data files.

RadioID asks apps to use its daily files instead of its API, so this module makes
no API calls. A file is downloaded only when the user asks for something in it,
reused for 24 hours, then deleted. What the user picked is kept in repeater_db.

Guide: https://radioid.net/data-access-guide
"""

import csv
import json
import pathlib
import threading
import time
from collections.abc import Iterator

import httpx

from . import keys, user_lists
from .continents import continent_of
from .models import Repeater, Talkgroup
from .paths import DATA_DIR

BASE_URL = "https://radioid.net/static"
REPEATERS, USERS, NXDN_USERS = "rptrs.json", "user.csv", "nxdn.csv"  # NXDN IDs: same columns as user.csv
# RadioID's other repeater lists (its Database Dump Files page), read like rptrs.json
OTHER_REPEATERS = {"P25": "p25_repeaters.json", "NXDN": "nxdn_repeaters.json", "DSTAR": "dstar_repeaters.json"}
CACHE_DIR = DATA_DIR / "radioid-files"
KEEP_SECONDS = 24 * 3600
_MAX_BYTES = 200 * 1024 * 1024
_USER_AGENT = "CodePluggerModified/1.0 (+https://github.com/Adarack/codeplugger-modified)"
_USER_COLUMNS = {"RADIO_ID", "CALLSIGN", "FIRST_NAME", "LAST_NAME", "CITY", "STATE", "COUNTRY"}
_lock = threading.Lock()
# What RadioID said about each file it sent (ETag, Last-Modified, when): headers only, never the data, which is still
# deleted after a day. With them a day-old file is asked again with If-None-Match, and an unchanged one isn't sent.
VERSIONS = DATA_DIR / "radioid-versions.json"


class Unchanged(Exception):
    """RadioID's files haven't changed since the saved rows were made from them, so nothing was downloaded."""


def _versions() -> dict:
    try:
        found = json.loads(VERSIONS.read_text())
        return found if isinstance(found, dict) else {}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        print(f"[radioid] {VERSIONS} can't be read ({type(e).__name__}: {e}); files are downloaded in full.")
        return {}


def _save_version(name: str, version: dict) -> None:
    found = _versions()
    found[name] = version
    try:
        VERSIONS.parent.mkdir(parents=True, exist_ok=True)
        VERSIONS.write_text(json.dumps(found))
    except OSError as e:
        print(f"[radioid] {VERSIONS} can't be written ({type(e).__name__}: {e}); the next download is in full.")


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------

def delete_old_files() -> None:
    for path in CACHE_DIR.glob("*"):
        try:
            if not 0 <= time.time() - path.stat().st_mtime + 60 < KEEP_SECONDS + 60:
                path.unlink()
        except FileNotFoundError:
            pass


def _load_repeaters(path: pathlib.Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = next((v for v in data.values() if isinstance(v, list)), None)
    if not data or not isinstance(data[0], dict) or "callsign" not in data[0]:
        raise ValueError(f"{path.name.removesuffix('.part')} isn't a repeater list (no records with a callsign)")
    return data


def _read_users(path: pathlib.Path) -> Iterator[dict]:
    with open(path, newline="", encoding="utf-8-sig", errors="replace") as f:
        reader = csv.DictReader(f, restval="")
        if not _USER_COLUMNS <= set(reader.fieldnames or []):
            raise ValueError(f"{path.name.removesuffix('.part')} isn't a user list (it lacks the columns "
                             f"{', '.join(sorted(_USER_COLUMNS - set(reader.fieldnames or [])))})")
        yield from reader


def _file(name: str, since: float | None = None) -> pathlib.Path | None:
    """
    Path of a file no older than 24 hours, downloading it if needed. With `since` (when the saved rows were made),
    a file RadioID sent no later than that is asked for with If-None-Match / If-Modified-Since; None means RadioID
    answered 304, unchanged. After a 304 it isn't asked again for a day.
    """
    with _lock:  # a second request waits for the first download instead of repeating it
        delete_old_files()
        path = CACHE_DIR / name
        if path.exists():
            return path
        headers = {"User-Agent": _USER_AGENT}
        known = _versions().get(name) if since is not None else None
        if known and known.get("at", float("inf")) <= since and (known.get("etag") or known.get("modified")):
            if time.time() - known.get("checked", 0) < KEEP_SECONDS:
                return None  # RadioID said it was unchanged less than a day ago
            if known.get("etag"):
                headers["If-None-Match"] = known["etag"]
            if known.get("modified"):
                headers["If-Modified-Since"] = known["modified"]
        if key := keys.get("radioid"):  # redirects are off, so only radioid.net gets it
            headers["X-API-Token"] = key
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        partial = CACHE_DIR / (name + ".part")
        try:
            with (httpx.Client(timeout=60.0, follow_redirects=False) as client,
                  client.stream("GET", f"{BASE_URL}/{name}", headers=headers) as resp):
                if resp.status_code == 304 and known:
                    _save_version(name, {**known, "checked": time.time()})
                    return None
                resp.raise_for_status()
                size = 0
                with open(partial, "wb") as out:
                    for chunk in resp.iter_bytes():
                        size += len(chunk)
                        if size > _MAX_BYTES:
                            raise ValueError(f"{name} is larger than {_MAX_BYTES // (1024 * 1024)} MB, more than any "
                                             "real list, so it was not kept")
                        out.write(chunk)
                version = {"etag": resp.headers.get("ETag", ""), "modified": resp.headers.get("Last-Modified", "")}
            if name == REPEATERS or name in OTHER_REPEATERS.values():
                _load_repeaters(partial)
            elif next(_read_users(partial), None) is None:
                raise ValueError(f"{name} has no users in it")
            partial.replace(path)
            _save_version(name, {**version, "at": time.time(), "checked": 0})
        finally:
            partial.unlink(missing_ok=True)
        return path


def _all_or_unchanged(names: list[str], since: float | None) -> dict[str, pathlib.Path | None]:
    """
    The files, or Unchanged when RadioID says none of them changed since `since`. When only some changed, the
    unchanged ones are downloaded too, since the rows are made from all of them. A file RadioID doesn't offer (404)
    is left out of the answer.
    """
    paths: dict[str, pathlib.Path | None] = {}
    for name in names:
        try:
            paths[name] = _file(name, since)
        except httpx.HTTPStatusError as e:
            if e.response.status_code != 404 or name == REPEATERS or name == USERS:
                raise
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            (CACHE_DIR / (name + ".missing")).touch()
    if since is not None and paths and all(p is None for p in paths.values()):
        raise Unchanged(", ".join(paths))
    return {name: p if p is not None else _file(name) for name, p in paths.items()}


# ---------------------------------------------------------------------------
# Repeaters
# ---------------------------------------------------------------------------

_COUNTRY_NAMES = {"usa": "united states", "us": "united states", "united states of america": "united states"}


def _in(r: dict, state: str, country: str, status_needed: bool = True) -> bool:
    """In the state and country, and listed as working. The D-STAR list says "USA", "MA" and "LISTED"."""
    status = str(r.get("status", "")).lower()
    theirs = str(r.get("country", "")).strip().lower()
    return (_COUNTRY_NAMES.get(theirs, theirs) == country.lower()
            and user_lists._state(str(r.get("state", "")).strip()).lower() == state.lower()
            and (status in ("active", "on-air", "listed") if status_needed or status else True))


def _offered(name: str) -> bool:
    missing = CACHE_DIR / (name + ".missing")   # RadioID doesn't offer it: not asked again for a day
    return not (missing.exists() and time.time() - missing.stat().st_mtime < KEEP_SECONDS)


def repeater_rows(state: str, country: str = "United States", since: float | None = None) -> list[dict]:
    """
    Usable repeaters in one state, ready for repeater_db: DMR, then RadioID's P25, NXDN and D-STAR ones. With
    `since`, raises Unchanged when RadioID's files haven't changed since then.
    """
    names = [REPEATERS] + [n for n in OTHER_REPEATERS.values() if _offered(n)]
    paths = _all_or_unchanged(names, since)
    rows = [user_lists.radioid_row(r) for r in _load_repeaters(paths[REPEATERS]) if _in(r, state, country)]
    return [r for r in rows if r] + _other_rows(state, country, paths)


def _other_rows(state: str, country: str, paths: dict) -> list[dict]:
    out = []
    for mode, name in OTHER_REPEATERS.items():
        if paths.get(name) is None:
            continue
        out += [row for r in _load_repeaters(paths[name]) if _in(r, state, country, status_needed=False)
                if (row := user_lists.radioid_other_row(r, mode))]
    return out


def other_repeater_rows(state: str, country: str = "United States") -> list[dict]:
    """RadioID's P25, NXDN and D-STAR repeaters in one state (rows with a "mode"). A list it doesn't offer is skipped."""
    paths = _all_or_unchanged([n for n in OTHER_REPEATERS.values() if _offered(n)], None)
    return _other_rows(state, country, paths)


def search_repeaters(*, state: str = "", city: str = "", country: str = "United States",
                     networks: list[str] | None = None) -> list[Repeater]:
    """Repeaters for the command line, optionally limited to a city and to exact network names."""
    wanted = {n.lower() for n in networks or []}
    return [Repeater(
        callsign=r["callsign"], city=r["city"], state=r["state"], country=r["country"], rx_freq=r["rx_freq"],
        offset=round(r["tx_freq"] - r["rx_freq"], 5), color_code=r["color_code"], network=r["network"], status="on-air",
        talkgroups=[Talkgroup(tg, slot, name) for slot, tg, name in r["talkgroups"]],
    ) for r in repeater_rows(state, country)
        if (not city or r["city"].lower() == city.lower()) and (not wanted or r["network"].lower() in wanted)]


# ---------------------------------------------------------------------------
# People
# ---------------------------------------------------------------------------

def lookup_user(dmr_id: int) -> dict | None:
    """The person with this DMR ID, or None."""
    wanted = str(dmr_id)
    for row in _read_users(_file(USERS)):
        if row["RADIO_ID"] == wanted:
            return {"id": dmr_id, "callsign": row["CALLSIGN"], "fname": row["FIRST_NAME"], "surname": row["LAST_NAME"],
                    "city": row["CITY"], "state": row["STATE"], "country": row["COUNTRY"]}
    return None


def _person(row: dict, radio_id: int) -> dict:
    return {"id": radio_id, "callsign": row["CALLSIGN"], "fname": row["FIRST_NAME"], "surname": row["LAST_NAME"],
            "city": row["CITY"], "state": row["STATE"], "country": row["COUNTRY"]}


def lookup_nxdn(nxdn_id: int) -> dict | None:
    """The person with this NXDN ID (RadioID's NXDN list), or None."""
    wanted = str(nxdn_id)
    for row in _read_users(_file(NXDN_USERS)):
        if row["RADIO_ID"] == wanted:
            return _person(row, nxdn_id)
    return None


def ids_for_callsign(callsign: str, nxdn: bool = False) -> list[dict]:
    """Everyone RadioID lists under this call sign, from the DMR list (or the NXDN list), lowest ID first."""
    wanted, out = callsign.strip().upper(), []
    for row in _read_users(_file(NXDN_USERS if nxdn else USERS)):
        if row["CALLSIGN"].strip().upper() == wanted:
            try:
                out.append(_person(row, int(row["RADIO_ID"])))
            except ValueError:
                continue
    return sorted(out, key=lambda p: p["id"])


def contact_rows_by_continent(continents: list[str], since: float | None = None
                              ) -> tuple[dict[str, list[dict]], dict[str, int]]:
    """
    Everyone registered in a country on these continents, by continent, from one read of the user list.
    Also how many people live in each country that is not matched to any continent.
    """
    wanted = set(continents)
    found: dict[str, list[dict]] = {c: [] for c in continents}
    unmatched: dict[str, int] = {}
    for r in _read_users(_all_or_unchanged([USERS], since)[USERS]):
        country = r["COUNTRY"].strip()
        continent = continent_of(country)
        if not continent:
            unmatched[country or "(no country)"] = unmatched.get(country or "(no country)", 0) + 1
        elif continent in wanted and (row := user_lists.contact_row(r)):
            found[continent].append(row)
    return found, unmatched


def contact_rows(state: str, country: str = "United States", since: float | None = None) -> list[dict]:
    """Everyone registered in one state, ready for repeater_db. With `since`, Unchanged when the file is the same."""
    rows = [user_lists.contact_row(r) for r in _read_users(_all_or_unchanged([USERS], since)[USERS])
            if r["STATE"].strip().lower() == state.lower() and r["COUNTRY"].strip().lower() == country.lower()]
    return [r for r in rows if r]
