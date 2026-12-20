"""
Fill the local database from RadioID, RepeaterBook and BrandMeister.

Runs only when the user asks, for the states they chose. Nothing is refreshed on
a schedule or retried: both sites ask for that, and RepeaterBook requires it.
"""

import httpx

from . import brandmeister, keys, radioid, repeater_db, user_lists

MAX_STATES = 10
REPEATERBOOK_URL = "https://www.repeaterbook.com/api/export.php"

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
    """A problem worded for the user. Stops the whole run."""


def explain(site: str, error: Exception) -> str:
    """Describe a failed request without including the request itself."""
    if isinstance(error, httpx.HTTPStatusError):
        code = error.response.status_code
        if code == 429:
            wait = error.response.headers.get("Retry-After", "")
            return f"{site} says there were too many requests. Try again " + (
                f"in {wait} seconds." if wait.isdigit() else "later.")
        if code in (401, 403):
            return f"{site} refused the request (HTTP {code}). Check your key and that your account includes API access."
        return f"{site} answered with HTTP {code}."
    if isinstance(error, httpx.HTTPError):
        return f"{site} could not be reached."
    return f"{site} sent data this app could not read."


def _repeaterbook(state: str) -> list[dict]:
    if state not in _FIPS:
        raise FetchError(f"RepeaterBook search is not available for {state}.")
    # Redirects stay off so the token can only ever reach repeaterbook.com.
    with httpx.Client(timeout=30.0, follow_redirects=False) as client:
        resp = client.get(REPEATERBOOK_URL, params={"state_id": _FIPS[state], "mode": "analog"}, headers={
            "X-RB-App-Token": keys.get("repeaterbook"), "User-Agent": keys.get("repeaterbook_user_agent")})
    for code, reason in _REPEATERBOOK_ERRORS.items():
        if code in resp.text[:2000]:
            raise FetchError(f"RepeaterBook refused the request: {reason}.")
    resp.raise_for_status()
    results = resp.json()["results"]
    rows = [user_lists.repeaterbook_api_row(r, state) for r in results
            if r.get("FM Analog") == "Yes" and "off" not in str(r.get("Operational Status", "")).lower()]
    return [r for r in rows if r]


def _radioid(state: str) -> list[dict]:
    results = radioid._paginate("/dmr/repeater/", {"country": "United States", "state": state})
    rows = [user_lists.radioid_api_row(r) for r in results if str(r.get("status", "")).lower() == "on-air"]
    return [r for r in rows if r and r["state"] == state]


_SITES = {"radioid": ("RadioID", _radioid, "radioid"),
          "repeaterbook": ("RepeaterBook", _repeaterbook, "repeaterbook_api")}


def fetch_states(service: str, states: list[str]) -> list[dict]:
    """Replace what is stored for each state. Returns one message per state."""
    site, fetch, kind = _SITES[service]
    if service == "repeaterbook" and not (keys.get("repeaterbook") and keys.get("repeaterbook_user_agent")):
        raise FetchError("RepeaterBook needs your token and the User-Agent it approved for this app.")
    messages = []
    for state in states:
        try:
            rows = fetch(state)
        except (FetchError, httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as e:
            text = str(e) if isinstance(e, FetchError) else explain(site, e)
            return messages + [{"text": f"{state}: {text}", "error": True}]
        if not rows:
            messages.append({"text": f"{state}: {site} returned no usable repeaters, so nothing was changed.", "error": True})
            continue
        conn = repeater_db.get_connection()
        try:
            saved = repeater_db.replace_state(conn, kind, state, rows)
        finally:
            conn.close()
        messages.append({"text": f"{state}: {saved} repeaters saved from {site}.", "error": False})
    return messages


def fetch_brandmeister() -> list[dict]:
    key = keys.get("brandmeister")
    if not key:
        raise FetchError("BrandMeister needs your API key.")
    try:
        names = brandmeister.get_all_talkgroups(key, force_refresh=True)
        devices = brandmeister.get_all_devices(key, force_refresh=True)
        repeaters = len(brandmeister.build_repeater_index(devices))
    except (httpx.HTTPError, ValueError, TypeError, AttributeError) as e:
        return [{"text": explain("BrandMeister", e), "error": True}]
    return [{"text": f"{len(names)} talkgroups and {repeaters} repeater callsigns saved from BrandMeister.", "error": False}]
