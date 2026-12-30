"""
Fill the local database from RadioID, RepeaterBook and BrandMeister.

Runs only when the user asks, for the states they chose. Nothing is refreshed on
a schedule or retried: both sites ask for that, and RepeaterBook requires it.
"""

import json
import math
import time
from time import monotonic as _monotonic, sleep as _sleep
from email.utils import parsedate_to_datetime

import httpx

from . import brandmeister, dmr_networks, dstarinfo, dvref, keys, radioid, radioreference, repeater_db, user_lists, users

MAX_STATES = 10
REPEATERBOOK_DAILY_REQUESTS = 10  # in any 24 hours, except those refused as too many
# Seconds between RepeaterBook requests. Six states sent within 13 seconds got the sixth refused as
# too many; RepeaterBook does not publish its rate limit, so this is cautious.
REPEATERBOOK_SPACING = 15.0
_last_request = float("-inf")  # monotonic time of the last RepeaterBook request
REPEATERBOOK_URL = "https://www.repeaterbook.com/api/export.php"
# Approved by RepeaterBook for this app only (agreement App #179). RepeaterBook refuses any other value.
# A modified copy needs its own approval and its own User-Agent.
REPEATERBOOK_USER_AGENT = "CodePluggerModified/1.0 (+https://github.com/Adarack/codeplugger-modified; admin@adarack.net)"

# RepeaterBook identifies US states by FIPS code.
_FIPS = {name: f"{code:02d}" for code, name in {
    1: "Alabama", 2: "Alaska", 4: "Arizona", 5: "Arkansas", 6: "California", 8: "Colorado", 9: "Connecticut",
    10: "Delaware", 11: "District of Columbia", 12: "Florida", 13: "Georgia", 15: "Hawaii", 16: "Idaho",
    17: "Illinois", 18: "Indiana", 19: "Iowa", 20: "Kansas", 21: "Kentucky", 22: "Louisiana", 23: "Maine",
    24: "Maryland", 25: "Massachusetts", 26: "Michigan", 27: "Minnesota", 28: "Mississippi", 29: "Missouri",
    30: "Montana", 31: "Nebraska", 32: "Nevada", 33: "New Hampshire", 34: "New Jersey", 35: "New Mexico",
    36: "New York", 37: "North Carolina", 38: "North Dakota", 39: "Ohio", 40: "Oklahoma", 41: "Oregon",
    42: "Pennsylvania", 44: "Rhode Island", 45: "South Carolina", 46: "South Dakota", 47: "Tennessee",
    48: "Texas", 49: "Utah", 50: "Vermont", 51: "Virginia", 53: "Washington", 54: "West Virginia",
    55: "Wisconsin", 56: "Wyoming"}.items()}

_REPEATERBOOK_ERRORS = {
    "ua_mismatch": "the User-Agent does not match the one RepeaterBook approved for this app",
    "auth_scope_denied": "the token is not approved for this kind of search",
    "auth_revoked": "the token has been revoked",
    "auth_inactive": "the token or the app's approval is not active",
    "auth_invalid": "the token is not valid",
    "auth_missing": "RepeaterBook did not accept the token",
}


class FetchError(Exception):
    """A problem worded for the user. Stops the whole run, unless it says how long to wait first."""

    def __init__(self, text: str, retry_after: float | None = None):
        super().__init__(text)
        self.retry_after = retry_after


# A download that is asked to wait is tried again by itself, if the wait is short.
AUTO_RETRY_MAX_WAIT = 300.0  # seconds; a longer pause is reported instead
AUTO_RETRIES = 3


def _no_progress(done: int, total: int, text: str, wait: float = 0.0) -> None:
    """Progress callback: done of total steps, what is happening, and seconds of waiting ahead."""


def _asked_wait(error: Exception) -> float | None:
    """Seconds the site asked to wait before trying again, or None when it didn't ask."""
    if isinstance(error, FetchError):
        return error.retry_after
    if isinstance(error, httpx.HTTPStatusError) and error.response.status_code == 429:
        value = error.response.headers.get("Retry-After", "").strip()
        return float(value) if value.isdigit() else 60.0
    return None


def _with_retries(call, label: str, site: str, progress, done: int, total: int):
    """Run call, waiting and trying again when the site asks for a short pause."""
    for attempt in range(AUTO_RETRIES + 1):
        try:
            return call()
        except (FetchError, httpx.HTTPStatusError) as e:
            wait = _asked_wait(e)
            if wait is None or wait > AUTO_RETRY_MAX_WAIT or attempt == AUTO_RETRIES:
                raise
            wait = max(1.0, wait) + 1
            progress(done, total, f"{label}: {site} asked for a pause. Trying again by itself.", wait)
            _sleep(wait)
            progress(done, total, label)


def _path(error: httpx.HTTPError) -> str:
    """The failed request's path, without its query: every site here takes keys in headers, never in the path."""
    try:
        return error.request.url.path
    except RuntimeError:  # an error made without a request
        return ""


def _connect_reason(error: Exception) -> str:
    """Why a connection failed, in words, from the error's own text (which names no key)."""
    text = str(error).lower()
    if any(s in text for s in ("name or service not known", "nodename nor servname", "getaddrinfo", "no address",
                               "temporary failure in name resolution", "name resolution")):
        return "its address couldn't be looked up from the server (DNS)"
    if "certificate" in text or "ssl" in text or "tls" in text:
        return "the secure connection failed (certificate or TLS problem)"
    if "refused" in text:
        return "it refused the connection"
    if "unreachable" in text or "no route" in text:
        return "the server has no network route to it"
    return "the connection failed"


def explain(site: str, error: Exception) -> str:
    """Say what failed and why, naming the request's path but never a key."""
    if isinstance(error, httpx.HTTPStatusError):
        code, path = error.response.status_code, _path(error)
        where = f" for {path}" if path else ""
        if code == 429:
            wait = error.response.headers.get("Retry-After", "")
            return f"{site} says there were too many requests. Try again " + (
                f"in {wait} seconds." if wait.isdigit() else "later.")
        if code in (401, 403):
            return f"{site} refused the request (HTTP {code}){where}. Check your key and what your account allows."
        if code == 404:
            return f"{site} has nothing at {path or 'that address'} (HTTP 404): it may have moved or been switched off."
        if code >= 500:
            return f"{site} had a problem on its side (HTTP {code}){where}. Try again later."
        return f"{site} answered with HTTP {code}{where}."
    if isinstance(error, httpx.TimeoutException):
        return f"{site} didn't answer in time" + (f" ({_path(error)})" if _path(error) else "") + ". Try again later."
    if isinstance(error, httpx.ConnectError):
        return f"{site} could not be reached: {_connect_reason(error)}."
    if isinstance(error, (httpx.RemoteProtocolError, httpx.ReadError)):
        return f"{site} closed the connection before it finished answering. Try again later."
    if isinstance(error, httpx.HTTPError):
        return f"{site} could not be reached ({type(error).__name__})."
    if isinstance(error, json.JSONDecodeError):
        return f"{site} sent data this app could not read: it wasn't valid JSON."
    if isinstance(error, ValueError):  # this app's own checks say what was wrong
        return f"{site} sent data this app could not read" + (f": {error}." if str(error) else ".")
    return f"{site} sent data in a layout this app doesn't expect ({type(error).__name__}: {error})."


class Skip(Exception):
    """This state needs no request. The run continues."""


def _wait(seconds: float) -> str:
    minutes = max(1, math.ceil(seconds / 60))
    return f"{minutes} minutes" if minutes < 120 else f"{math.ceil(minutes / 60)} hours"


def _clock(at: float) -> str:
    """A time of day in the server's time zone, such as 06:39."""
    return time.strftime("%H:%M", time.localtime(at))


def paused_until(site: str) -> float:
    """Until when the site's download button is off: a pause it asked for, or for DVRef an hour after a failed try."""
    conn = repeater_db.get_connection()
    try:
        until = repeater_db.site_paused_until(conn, site)
        if site in ("dvref", *NETWORK_SITES) and (tried := repeater_db.last_attempt(conn, site)):
            good = repeater_db.last_download(conn, site)
            if not good or good[0] < tried:  # the last try failed
                until = max(until, tried + dvref.ATTEMPT_GAP)
        return until
    finally:
        conn.close()


_AGE_SERVICES = {  # service: (what a row is, kept for a day only, can be downloaded once a day)
    "radioid": ("state", False, False), "radioid_contacts": ("continent", False, False),
    "repeaterbook": ("state", True, False), "nedecn": ("", False, True), "brandmeister": ("", False, True),
    "dvref": ("", False, True), "tgif": ("", False, True), "freestar": ("", False, True),
    "dstarinfo": ("", False, True), "radioreference": ("county", True, False),
}


def _ago(seconds: float) -> str:
    minutes = max(0, round(seconds / 60))
    if minutes < 1:
        return "just now"
    if minutes < 90:
        return f"{minutes} min ago"
    hours = round(minutes / 60)
    return f"{hours} h ago" if hours < 48 else f"{round(hours / 24)} days ago"


def _in(seconds: float) -> str:
    minutes = max(1, round(seconds / 60))
    return f"{minutes} min" if minutes < 90 else f"{round(minutes / 60)} h"


def _when(at: float, now: float) -> str:
    """A time of day, with "tomorrow" or the date when it isn't today."""
    day, today = time.localtime(at), time.localtime(now)
    if day[:3] == today[:3]:
        return _clock(at)
    if (at - now) < 2 * 86400 and time.localtime(now + 86400)[:3] == day[:3]:
        return f"{_clock(at)} tomorrow"
    return f"{_clock(at)} on {time.strftime('%b %d', day)}"


def download_ages(now: float | None = None) -> dict[str, str]:
    """One line for each download box: how old its data is, when it expires, and when it can be downloaded again."""
    now = time.time() if now is None else now
    uid = users.user_id()
    conn = repeater_db.get_connection()
    try:  # RepeaterBook's and RadioReference's downloads are each account's own: only this account's count
        rows = conn.execute("SELECT service, state, MAX(CASE WHEN ok = 1 THEN at END), MAX(at) FROM downloads "
                            "WHERE service NOT IN ('repeaterbook', 'radioreference') OR user_id IS ? "
                            "GROUP BY service, state", (uid,)).fetchall()
    finally:
        conn.close()
    found: dict[str, list[tuple[str, float | None, float]]] = {}
    for service, state, good, tried in rows:
        found.setdefault(service, []).append((state or "", good, tried))
    out = {}
    for service, (unit, expires, daily) in _AGE_SERVICES.items():
        entries = found.get(service, [])
        good = [(s, g) for s, g, _ in entries if g]
        tried = max((t for _, _, t in entries), default=0.0)
        newest = max((g for _, g in good), default=0.0)
        if not good:
            text = "Not downloaded yet."
        elif unit:
            oldest_state, oldest = min(good, key=lambda sg: sg[1])
            if len(good) == 1:
                text = f"Downloaded for 1 {unit} ({oldest_state}), {_ago(now - newest)}."
            else:
                text = (f"Downloaded for {len(good)} {unit}s: newest {_ago(now - newest)}, "
                        f"oldest {_ago(now - oldest)} ({oldest_state}).")
        else:
            text = f"Downloaded {_ago(now - newest)}."
        if expires and good:
            gone = sorted(s for s, g in good if now - g >= repeater_db.DAY)
            live = [g for s, g in good if now - g < repeater_db.DAY]
            if gone:
                text += f" Deleted after 24 hours for {', '.join(gone)}: download again to use them."
            if live:
                text += f" Kept 24 hours: the next is deleted in {_in(min(live) + repeater_db.DAY - now)}."
        if tried > newest:
            text += f" The last try, at {_when(tried, now)}, saved nothing."
        until = paused_until(service) if service in ("repeaterbook", "dvref", *NETWORK_SITES) else 0.0
        if daily and newest and now - newest < repeater_db.DAY:
            until = max(until, newest + repeater_db.DAY)
        if until > now:
            text += f" Can be downloaded again after {_when(until, now)} (in {_in(until - now)})."
        out[service] = text
    return out


def _retry_after(value: str, now: float) -> float:
    """Seconds to stay away after a 429: what the site asks for, or an hour if it does not say."""
    try:
        seconds = float(value) if value.strip().isdigit() else parsedate_to_datetime(value).timestamp() - now
    except (ValueError, TypeError, OverflowError):
        return 3600.0
    return max(60.0, seconds)


def _allow_repeaterbook(state: str) -> float:
    """Enforce the request limits, and count the request that is about to be made. Returns its time.
    The 10 a day and one per state a day count per account (each with its own token: RepeaterBook's approval of this
    app as a distributed client); the 15 seconds between requests and a pause RepeaterBook asks for are for everyone,
    as all requests leave from this one server."""
    now = time.time()
    uid = users.user_id()  # (before the connection: it may open one of its own)
    conn = repeater_db.get_connection()
    try:
        paused_until, used, repeated = repeater_db.repeaterbook_limits(conn, state, now, uid)
        if paused_until > now:
            raise FetchError(f"RepeaterBook asked for a pause. Try again in {_wait(paused_until - now)}.",
                             retry_after=paused_until - now)
        if repeated:  # even if it failed or the list was deleted: RepeaterBook's agreement allows one a day
            raise Skip("already requested in the last 24 hours. RepeaterBook allows one request per state in 24 hours, "
                       "so nothing was changed.")
        if used >= REPEATERBOOK_DAILY_REQUESTS:
            raise FetchError(f"you have reached your limit of {REPEATERBOOK_DAILY_REQUESTS} RepeaterBook requests in "
                             "24 hours. Try again later.")
        repeater_db.log_repeaterbook_request(conn, state, now, uid)
    finally:
        conn.close()
    return now


def _forget_repeaterbook(state: str, at: float) -> None:
    """A request refused as too many returned nothing: it doesn't use up the state's one a day."""
    conn = repeater_db.get_connection()
    try:
        repeater_db.forget_repeaterbook_request(conn, state, at)
    finally:
        conn.close()


def _pause_repeaterbook(retry_after: str) -> float:
    now = time.time()
    seconds = _retry_after(retry_after, now)
    conn = repeater_db.get_connection()
    try:
        repeater_db.pause_repeaterbook(conn, now + seconds)
    finally:
        conn.close()
    return seconds


def _repeaterbook(state: str) -> list[dict]:
    if state not in _FIPS:
        raise FetchError(f"RepeaterBook search is not available for {state}.")
    global _last_request
    if (wait := _last_request + REPEATERBOOK_SPACING - _monotonic()) > 0:
        _sleep(wait)
    at = _allow_repeaterbook(state)
    _last_request = _monotonic()
    # Redirects stay off so the token can only ever reach repeaterbook.com.
    with httpx.Client(timeout=30.0, follow_redirects=False) as client:
        # Every mode in the one request a state gets a day: the analog repeaters, and the DMR (and for WaveX the
        # other digital) repeaters, where RepeaterBook comes first (CLAUDE.md, data source precedence)
        resp = client.get(REPEATERBOOK_URL, params={"state_id": _FIPS[state]}, headers={
            "X-RB-App-Token": keys.get("repeaterbook"), "User-Agent": REPEATERBOOK_USER_AGENT})
    if resp.status_code == 429 or (resp.status_code != 200 and "rate_limited" in resp.text[:2000]):
        seconds = _pause_repeaterbook(resp.headers.get("Retry-After", ""))
        _forget_repeaterbook(state, at)
        raise FetchError(f"RepeaterBook says there were too many requests. Downloads are paused for {_wait(seconds)}; "
                         f"{state} can be requested again after that.", retry_after=seconds)
    for code, reason in _REPEATERBOOK_ERRORS.items():
        if code in resp.text[:2000]:
            raise FetchError(f"RepeaterBook refused the request: {reason}.")
    resp.raise_for_status()
    results = resp.json()["results"]
    fields = {k for r in results[:200] if isinstance(r, dict) for k in r}
    if fields:  # the field names only, to check the spellings used for the digital modes
        conn = repeater_db.get_connection()
        try:
            repeater_db.save_site_fields(conn, "repeaterbook", fields)
        finally:
            conn.close()
    rows = [user_lists.repeaterbook_api_row(r, state) for r in results
            if r.get("FM Analog") == "Yes" and "off" not in str(r.get("Operational Status", "")).lower()]
    return [r for r in rows if r] + [d for r in results for d in user_lists.repeaterbook_digital_rows(r, state)]


# service -> (site, function, where it is stored, what it is)
_SITES = {"radioid": ("RadioID", radioid.repeater_rows, "radioid", "repeaters"),
          "radioid_contacts": ("RadioID", radioid.contact_rows, "radioid_contacts", "contacts"),
          "repeaterbook": ("RepeaterBook", _repeaterbook, "repeaterbook_api", "repeaters")}


def fetch_states(service: str, states: list[str], progress=_no_progress) -> list[dict]:
    """Replace what is stored for each state. Returns one message per state."""
    site, fetch, kind, things = _SITES[service]
    if service == "repeaterbook" and not keys.get("repeaterbook"):
        raise FetchError("RepeaterBook needs your own token for this app.")
    if service in ("radioid", "radioid_contacts") and not keys.get("radioid"):
        raise FetchError("RadioID downloads need your own RadioID key. Save it above. "
                         "Repeaters already saved can be used without one.")
    uid = users.user_id()
    messages = []
    for i, state in enumerate(states):
        label = f"{state} ({i + 1} of {len(states)})"
        progress(i, len(states), label)
        since = None
        if service in ("radioid", "radioid_contacts"):  # RadioID is asked if its file changed since these were saved
            conn = repeater_db.get_connection()
            try:
                since = repeater_db.saved_since(conn, service, kind, state)
            finally:
                conn.close()
        try:
            rows = _with_retries(lambda: fetch(state, since=since) if since is not None else fetch(state),
                                 label, site, progress, i, len(states))
        except Skip as e:
            messages.append({"text": f"{state}: {e}", "error": False})
            continue
        except radioid.Unchanged:
            _log(uid, service, state, True)
            messages.append({"text": f"{state}: RadioID's list hasn't changed since {_clock(since)} on "
                                     f"{time.strftime('%b %d', time.localtime(since))}, so it wasn't downloaded "
                                     f"again. The saved {things} are kept.", "error": False})
            continue
        except (FetchError, httpx.HTTPError, OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            text = str(e) if isinstance(e, FetchError) else explain(site, e)
            _log(uid, service, state, False)
            return messages + [{"text": f"{state}: {text}", "error": True}]
        if not rows:
            _log(uid, service, state, False)
            messages.append({"text": f"{state}: {site} returned no usable {things}, so nothing was changed.", "error": True})
            continue
        conn = repeater_db.get_connection()
        try:
            saved = repeater_db.replace_state(conn, kind, state, rows, uid)
            repeater_db.log_download(conn, uid, service, state, True)
        finally:
            conn.close()
        messages.append({"text": f"{state}: {saved} {things} saved from {site}.", "error": False})
    progress(len(states), len(states), "Done")
    return messages


def fetch_continents(continents: list[str], progress=_no_progress) -> list[dict]:
    """
    RadioID contacts for whole continents, each saved as one list. RadioID's user list is one file
    for everyone, kept for a day, so this asks RadioID at most once a day whatever is chosen.
    """
    if not keys.get("radioid"):
        raise FetchError("RadioID downloads need your own RadioID key. Save it above. "
                         "Contacts already saved can be used without one.")
    uid = users.user_id()
    progress(0, len(continents) + 1, "RadioID's user list")
    conn = repeater_db.get_connection()
    try:  # asked only if the list changed, when every continent is still saved
        saved = [repeater_db.saved_since(conn, "radioid_contacts", "radioid_contacts", c) for c in continents]
    finally:
        conn.close()
    since = min(saved) if saved and None not in saved else None
    try:
        found, unmatched = _with_retries(lambda: radioid.contact_rows_by_continent(continents, since=since),
                                         "RadioID's user list", "RadioID", progress, 0, len(continents) + 1)
    except radioid.Unchanged:
        for c in continents:
            _log(uid, "radioid_contacts", c, True)
        progress(len(continents) + 1, len(continents) + 1, "Done")
        return [{"text": f"RadioID's user list hasn't changed since {_clock(since)} on "
                         f"{time.strftime('%b %d', time.localtime(since))}, so it wasn't downloaded again. "
                         f"The saved contacts for {', '.join(continents)} are kept.", "error": False}]
    except (FetchError, httpx.HTTPError, OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        for c in continents:
            _log(uid, "radioid_contacts", c, False)
        return [{"text": str(e) if isinstance(e, FetchError) else explain("RadioID", e), "error": True}]
    messages = []
    for i, continent in enumerate(continents, 1):
        progress(i, len(continents) + 1, continent)
        rows = found[continent]
        if not rows:
            _log(uid, "radioid_contacts", continent, False)
            messages.append({"text": f"{continent}: RadioID has no one there, so nothing was changed.", "error": True})
            continue
        conn = repeater_db.get_connection()
        try:
            saved = repeater_db.replace_state(conn, "radioid_contacts", continent, rows)
            repeater_db.log_download(conn, uid, "radioid_contacts", continent, True)
        finally:
            conn.close()
        messages.append({"text": f"{continent}: {saved:,} people saved from RadioID.", "error": False})
    if unmatched:
        top = sorted(unmatched.items(), key=lambda kv: -kv[1])
        names = ", ".join(f"{name} ({n:,})" for name, n in top[:8]) + (f" and {len(top) - 8} more" if len(top) > 8 else "")
        messages.append({"text": f"{sum(unmatched.values()):,} people live in countries this app does not place on "
                                 f"a continent yet, so no continent download has them: {names}.", "error": False})
    progress(len(continents) + 1, len(continents) + 1, "Done")
    return messages


def _log(uid: int | None, service: str, state: str, ok: bool, message: str = "") -> None:
    conn = repeater_db.get_connection()
    try:
        repeater_db.log_download(conn, uid, service, state, ok, message=message)
    finally:
        conn.close()


def fetch_brandmeister(progress=_no_progress) -> list[dict]:
    """BrandMeister's talkgroups and repeaters, at most once a day for everyone: one shared copy is enough."""
    conn = repeater_db.get_connection()
    try:
        last = repeater_db.last_download(conn, "brandmeister")
    finally:
        conn.close()
    if last and (age := time.time() - last[0]) < repeater_db.DAY:
        hours = max(1, round((repeater_db.DAY - age) / 3600))
        return [{"text": "BrandMeister's talkgroups were downloaded less than a day ago"
                         + (f" by {last[1]}" if last[1] else "") + f". They can be downloaded again in about {hours} h.",
                 "error": False}]
    uid = users.user_id()
    key = keys.get("brandmeister")
    try:
        progress(0, 2, "Talkgroups")
        names = _with_retries(lambda: brandmeister.get_all_talkgroups(key, force_refresh=True),
                              "Talkgroups", "BrandMeister", progress, 0, 2)
        progress(1, 2, "Repeaters")
        devices = _with_retries(lambda: brandmeister.get_all_devices(key, force_refresh=True),
                                "Repeaters", "BrandMeister", progress, 1, 2)
        progress(2, 2, "Done")
        repeaters = len(brandmeister.build_repeater_index(devices))
    except (httpx.HTTPError, ValueError, TypeError, AttributeError) as e:
        _log(uid, "brandmeister", "", False)
        return [{"text": explain("BrandMeister", e), "error": True}]
    _log(uid, "brandmeister", "", True)
    return [{"text": f"{len(names)} talkgroups and {repeaters} repeater callsigns saved from BrandMeister.", "error": False}]


def fetch_dvref(progress=_no_progress) -> list[dict]:
    """
    DVRef's DMR networks, talkgroups and reflector lists, with the user's own token. The data is CC BY 4.0, so one
    copy is shared by everyone and kept; it is downloaded again at most once a day, as DVRef asks clients to cache.
    """
    conn = repeater_db.get_connection()
    try:
        last = repeater_db.last_download(conn, "dvref")
    finally:
        conn.close()
    if last and (age := time.time() - last[0]) < repeater_db.DAY:
        hours = max(1, round((repeater_db.DAY - age) / 3600))
        return [{"text": "DVRef's data was downloaded less than a day ago" + (f" by {last[1]}" if last[1] else "")
                         + f". It can be downloaded again in about {hours} h.", "error": False}]
    uid = users.user_id()
    if not keys.get("dvref"):  # nothing is sent, so it isn't an attempt
        return [{"text": "DVRef: Save your DVRef token first.", "error": True}]
    now = time.time()
    conn = repeater_db.get_connection()
    try:
        until = repeater_db.site_paused_until(conn, "dvref")
        tried = repeater_db.last_attempt(conn, "dvref")
    finally:
        conn.close()
    if until > now:  # DVRef asked for a pause: no request before it ends
        return [{"text": f"DVRef asked for a pause. It can be downloaded again after {_clock(until)} "
                         f"(in {_wait(until - now)}).", "error": True}]
    if (again := tried + dvref.ATTEMPT_GAP) > now:  # one attempt an hour, even a failed one
        return [{"text": f"DVRef was tried less than an hour ago. It can be tried again after {_clock(again)} "
                         f"(in {_wait(again - now)}).", "error": True}]
    conn = repeater_db.get_connection()
    try:
        done = repeater_db.dvref_round(conn, now)
        first = {dvref.network_key(n) for n in repeater_db.dmr_networks_in_use(conn)}
    finally:
        conn.close()
    try:  # a pause DVRef asks for is kept, never retried
        result = dvref.download(keys.get("dvref"), progress, done=done, first=first)
    except dvref.DvrefPause as e:
        until = now + _retry_after(e.retry_after, now)
        conn = repeater_db.get_connection()
        try:
            repeater_db.pause_site(conn, "dvref", until)
        finally:
            conn.close()
        text = (f"DVRef says there were too many requests and asked for a pause. It can be downloaded again after "
                f"{_clock(until)} (in {_wait(until - now)}). Nothing was changed.")
        _log(uid, "dvref", "", False, text)
        return [{"text": text, "error": True}]
    except dvref.DvrefError as e:
        _log(uid, "dvref", "", False, f"DVRef: {e}.")
        return [{"text": f"DVRef: {e}.", "error": True}]
    except (httpx.HTTPError, ValueError, TypeError, AttributeError) as e:
        text = explain("DVRef", e) + " Nothing was changed."
        _log(uid, "dvref", "", False, text)
        return [{"text": text, "error": True}]
    if not result["networks"]:
        text = "DVRef sent no DMR networks this app could read. Nothing was changed."
        _log(uid, "dvref", "", False, text)
        conn = repeater_db.get_connection()
        try:  # DVRef's answers as sent, so the reader can be fixed; what was saved before stays
            repeater_db.save_dvref_unread(conn, result["raw"])
        finally:
            conn.close()
        return [{"text": text, "error": True}]
    conn = repeater_db.get_connection()
    try:
        saved = repeater_db.merge_dvref(conn, result, now)
        text = dvref.summary(result, *saved)
        if result["left"]:  # this round goes on at the next attempt, an hour from now
            text += f"; the download can go on after {_clock(now + dvref.ATTEMPT_GAP)}."
            repeater_db.log_download(conn, uid, "dvref", "", False, message=text)
        else:
            text += " Everything is saved; DVRef can be downloaded again in a day."
            repeater_db.log_download(conn, uid, "dvref", "", True)
    finally:
        conn.close()
    return [{"text": text, "error": False}]


# --- Other DMR networks' talkgroup lists: public, no key, one shared copy, at most once a day ---
NETWORK_SITES = {"tgif": "TGIF", "freestar": "FreeSTAR", "dstarinfo": "DSTARInfo"}


def _network_gate(site: str, what: str) -> list[dict] | None:
    """A message when the list may not be downloaded now: done less than a day ago, a pause, or a failed try."""
    name, now = NETWORK_SITES[site], time.time()
    conn = repeater_db.get_connection()
    try:
        last = repeater_db.last_download(conn, site)
    finally:
        conn.close()
    if last and (age := now - last[0]) < repeater_db.DAY:
        hours = max(1, round((repeater_db.DAY - age) / 3600))
        return [{"text": f"{what} {'was' if what.endswith('list') else 'were'} downloaded less than a day ago"
                         + (f" by {last[1]}" if last[1] else "") + f". It can be downloaded again in about {hours} h.",
                 "error": False}]
    if (until := paused_until(site)) > now:  # a pause the site asked for, or an hour after a failed try
        return [{"text": f"{name} can be tried again after {_clock(until)} (in {_wait(until - now)}).", "error": True}]
    return None


def _network_failed(site: str, error: Exception) -> list[dict]:
    """Log a failed download; a 429 keeps the pause the site asked for."""
    name, now = NETWORK_SITES[site], time.time()
    if isinstance(error, httpx.HTTPStatusError) and error.response.status_code == 429:
        until = now + _retry_after(error.response.headers.get("Retry-After", ""), now)
        conn = repeater_db.get_connection()
        try:
            repeater_db.pause_site(conn, site, until)
        finally:
            conn.close()
        text = (f"{name} says there were too many requests. It can be downloaded again after {_clock(until)} "
                f"(in {_wait(until - now)}). Nothing was changed.")
    elif isinstance(error, dmr_networks.NetworkListError):
        text = str(error)
    else:
        text = explain(name, error) + " Nothing was changed."
    _log(users.user_id(), site, "", False, text)
    return [{"text": text, "error": True}]


def fetch_tgif(progress=_no_progress) -> list[dict]:
    """TGIF's talkgroup list (its public CSV download)."""
    if stop := _network_gate("tgif", "TGIF's talkgroup list"):
        return stop
    progress(0, 1, "TGIF talkgroups")
    try:
        groups = dmr_networks.download_tgif()
    except (httpx.HTTPError, dmr_networks.NetworkListError) as e:
        return _network_failed("tgif", e)
    progress(1, 1, "Done")
    conn = repeater_db.get_connection()
    try:
        repeater_db.save_network_list(conn, "tgif", groups)
        repeater_db.log_download(conn, users.user_id(), "tgif", "", True)
    finally:
        conn.close()
    far = sum(n > dmr_networks.MAX_DIALLED for n, _ in groups)
    return [{"text": f"{len(groups)} TGIF talkgroups saved"
                     + (f" ({far} with 7-digit numbers, which a hotspot's dial plan can't reach behind a prefix)" if far else "")
                     + ".", "error": False}]


def fetch_freestar(progress=_no_progress) -> list[dict]:
    """FreeSTAR's directory: SystemX's talkgroups, and FreeSTAR's NXDN, P25, YSF and M17 destinations."""
    if stop := _network_gate("freestar", "FreeSTAR's SystemX talkgroups"):
        return stop
    conn = repeater_db.get_connection()
    try:
        etag, _ = repeater_db.network_list(conn, "freestar_etag", "")
        have, _ = repeater_db.network_list(conn, "systemx")
    finally:
        conn.close()
    progress(0, 1, "FreeSTAR directory")
    try:
        found, etag = dmr_networks.download_freestar(etag if have else "")
    except (httpx.HTTPError, dmr_networks.NetworkListError) as e:
        return _network_failed("freestar", e)
    progress(1, 1, "Done")
    conn = repeater_db.get_connection()
    try:
        if found is None:  # 304: FreeSTAR's directory hasn't changed since the last download
            repeater_db.log_download(conn, users.user_id(), "freestar", "", True)
            return [{"text": f"FreeSTAR's directory hasn't changed: the {len(have)} SystemX talkgroups saved are current.",
                     "error": False}]
        repeater_db.save_network_list(conn, "systemx", found["talkgroups"])
        repeater_db.save_network_list(conn, "freestar_reflectors", found["reflectors"])
        repeater_db.save_network_list(conn, "freestar_etag", etag)
        repeater_db.log_download(conn, users.user_id(), "freestar", "", True)
    finally:
        conn.close()
    others = sum(len(v) for v in found["reflectors"].values())
    return [{"text": f"{len(found['talkgroups'])} SystemX talkgroups saved from FreeSTAR"
                     + (f", and {others} NXDN, P25, YSF and M17 destinations for the reflector tabs" if others else "")
                     + ".", "error": False}]


def fetch_dstarinfo(progress=_no_progress) -> list[dict]:
    """DSTARInfo's D-STAR reflector list (its public page; personal use, credited)."""
    if stop := _network_gate("dstarinfo", "DSTARInfo's D-STAR reflector list"):
        return stop
    progress(0, 1, "DSTARInfo reflectors")
    try:
        found = dstarinfo.download()
    except (httpx.HTTPError, dmr_networks.NetworkListError) as e:
        return _network_failed("dstarinfo", e)
    progress(1, 1, "Done")
    conn = repeater_db.get_connection()
    try:
        repeater_db.save_network_list(conn, "dstarinfo_reflectors", {"dstar": found})
        repeater_db.log_download(conn, users.user_id(), "dstarinfo", "", True)
    finally:
        conn.close()
    return [{"text": f"{len(found)} D-STAR reflector modules saved from DSTARInfo, for the D-STAR tab under Talkgroups.",
             "error": False}]


class RRStore:
    """RadioReference's structure answers, kept repeater_db.STRUCTURE_DAYS for every account (Session.store)."""

    def get(self, name: str):
        conn = repeater_db.get_connection()
        try:
            value, fresh = repeater_db.rr_list(conn, "structure:" + name, repeater_db.STRUCTURE_DAYS)
        finally:
            conn.close()
        return value if fresh else None

    def put(self, name: str, value) -> None:
        if value is None:
            return
        conn = repeater_db.get_connection()
        try:
            repeater_db.save_rr_list(conn, "structure:" + name, value)
        finally:
            conn.close()


def _rr_details(session, began: float, asked: int, reused: int) -> str:
    """For the server's copy of a county's message only (troubleshooting): requests, time, frequencies left out."""
    skipped = session.__dict__.get("_cache", {}).pop("skipped", {})
    return (f" [Server log: {session.requests - asked} requests to RadioReference, {session.reused - reused} answers"
            f" from stored lists, {time.monotonic() - began:.0f} s"
            + (f"; frequencies left out: {', '.join(f'{n} {why}' for why, n in sorted(skipped.items(), key=lambda x: -x[1]))}"
               if skipped else "") + "]")


def fetch_radioreference(counties: list[dict], username: str, password: str, agencies: bool, trunked: bool,
                         progress=_no_progress, tags: list[int] | None = None, repeaters: bool = True) -> list[dict]:
    """RadioReference's frequencies for these counties, with the user's own login (used here, never saved), into
    that account's own list. Each county replaces the account's last copy of it; all are deleted after 24 hours."""
    uid = users.user_id()
    try:
        session = radioreference.Session(username, password)
        session.store = RRStore()
    except radioreference.RRError as e:
        return [{"text": str(e), "error": True}]
    out, total = [], len(counties)
    for i, county in enumerate(counties[:radioreference.MAX_COUNTIES]):
        label = f"{county.get('name') or county['ctid']}, {county['state']}"
        progress(i, total, label)
        began, asked, reused = time.monotonic(), session.requests, session.reused
        try:
            rows = radioreference.county_rows(session, county, agencies, trunked,
                                              lambda text: progress(i, total, f"{label}: {text}"), tags, repeaters)
        except (radioreference.RRError, httpx.HTTPError) as e:
            text = (str(e) if isinstance(e, radioreference.RRError) else explain("RadioReference", e))
            _log(uid, "radioreference", label, False, text + _rr_details(session, began, asked, reused))
            out.append({"text": f"{label}: {text}" + (" The counties after it weren't downloaded." if i + 1 < total else ""),
                        "error": True})
            break
        conn = repeater_db.get_connection()
        try:
            saved = repeater_db.save_rr(conn, county["ctid"], rows, uid)
        finally:
            conn.close()
        kinds = {}
        for r in rows:
            k = ("trunked control channels" if r["kind"] == "trunk" else
                 {"ham": "ham repeaters", "gmrs": "GMRS repeaters"}.get(radioreference.repeater_kind(r))
                 or r["mode"].replace("FMN", "FM"))
            kinds[k] = kinds.get(k, 0) + 1
        left_out = session.__dict__.get("_cache", {}).pop("left_out", [])
        far = session.__dict__.get("_cache", {}).pop("far", [])
        tdma = session.__dict__.get("_cache", {}).pop("tdma", [])
        text = (f"{saved} frequenc{'y' if saved == 1 else 'ies'} saved from RadioReference"
                + (f" ({', '.join(f'{n} {k[:-1] if n == 1 and k.endswith(chr(115)) else k}' for k, n in kinds.items())})"
                   if kinds else "")
                + (f". Trunked systems left out: {'; '.join(left_out)}" if left_out else "")
                + (f". Wide-area systems, talkgroups elsewhere left out: {'; '.join(far)}" if far else "")
                + (f". Phase II (TDMA) talkgroups left out, WaveX hears Phase I only: {'; '.join(tdma)}" if tdma else "")
                + ". Only you see them; they're deleted after 24 hours.")
        conn = repeater_db.get_connection()
        try:   # the message is kept with the download (systems and counts only), so what was left out can be read later
            repeater_db.log_download(conn, uid, "radioreference", label, True,
                                     message=text + _rr_details(session, began, asked, reused))
        finally:
            conn.close()
        out.append({"text": f"{label}: {text}", "error": False})
    modes = session.__dict__.get("_cache", {}).get("tg_modes")
    if modes:   # the talkgroup mode letters RadioReference uses ("D", "T", "DE" ...), never the data: to check them
        conn = repeater_db.get_connection()
        try:
            repeater_db.save_site_fields(conn, "radioreference-tgmode", modes)
        finally:
            conn.close()
    progress(total, total, f"Done: {session.requests} requests to RadioReference")
    return out
