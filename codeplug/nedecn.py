"""
NEDECN (New England Digital Emergency Communications Network) repeaters.

NEDECN publishes its repeater list as a Google Sheet, with each repeater's coordinates,
frequencies, color code, and a link to its page on nedecn.org. The pages list the talkgroups
on each time slot, which are more current than RadioID's. The app reads the sheet and the pages
only when the user presses the download button, and at most once a day.
"""

import csv
import html
import io
import re
import time
from urllib.parse import urlsplit

import httpx

from .builder import _STATE_ABBREV
from .user_lists import _groups_in_text, in_ham_bands

SHEET_URL = ("https://docs.google.com/spreadsheets/d/1HXAw-SUQTo6Y_cHMMVl4eVGGkj5IcAk4qpprWBJJV6c"
             "/export?format=csv&gid=2034472484")
CREDIT_URL = "https://nedecn.org/"
_USER_AGENT = "CodePluggerModified/1.0 (+https://github.com/Adarack/codeplugger-modified)"
_PAUSE = 0.5  # seconds between page requests, to go easy on nedecn.org
_STATES = {abbr: name for name, abbr in _STATE_ABBREV.items()}


class NedecnError(Exception):
    """A problem worded for the user."""


def _number(value) -> float | None:
    match = re.search(r"[+-]?\d+(?:\.\d+)?", str(value or ""))
    return float(match.group()) if match else None


def _page_text(raw: str) -> str:
    """The page as text: table cells joined by " | ", one row or paragraph per line."""
    raw = re.sub(r"(?is)<(script|style|noscript)\b.*?</\1>", " ", raw)
    raw = re.sub(r"(?i)</t[dh]>\s*<t[dh][^>]*>", " | ", raw)
    raw = re.sub(r"(?i)<br\s*/?>|</(p|div|tr|h\d|li|figure|table)>", "\n", raw)
    return html.unescape(re.sub(r"<[^>]+>", "", raw))


_CALLSIGN = re.compile(r"\bCallsign\s*[:|]?\s*([A-Z]{1,2}\d[A-Z]{1,4})\b", re.I)
_FREQUENCY = re.compile(r"\bFrequency\s*[:|]?\s*(\d{3}\.\d+)", re.I)
_OFFSET = re.compile(r"\bOffset\s*[:|]?\s*([+-]?\s*\d+(?:\.\d+)?)", re.I)
_COLOR = re.compile(r"\bColou?r\s*Code\s*[:|]?\s*(\d{1,2})\b", re.I)
_SLOT_HEADING = re.compile(r"^\s*Time\s*slot\s*#?\s*([12])\s+Talk\s*groups", re.I)
_TABLE_ROW = re.compile(r"^\s*(\d{1,8})\s*\|\s*([^|]*)\|\s*(.+?)\s*$")


def _table_groups(block: str) -> dict:
    """Talkgroups from tables under "Timeslot 1 Talkgroups" headings: "759 | Full-Time | SKYWARN"."""
    groups, slot = {}, None
    for line in block.splitlines():
        if heading := _SLOT_HEADING.match(line):
            slot = int(heading.group(1))
        elif slot and (row := _TABLE_ROW.match(line)) and row.group(3).strip(" |"):
            groups.setdefault((slot, int(row.group(1))), row.group(3).strip(" |"))
    return groups


def parse_page(raw: str) -> list[dict]:
    """Every repeater on a NEDECN page: callsign, frequency, offset, color code and talkgroups."""
    text = _page_text(raw)
    starts = [m.start() for m in _CALLSIGN.finditer(text)]
    found = []
    for begin, end in zip(starts, starts[1:] + [len(text)]):
        block = text[begin:end]
        freq, offset, color = _FREQUENCY.search(block), _OFFSET.search(block), _COLOR.search(block)
        if not freq:
            continue
        groups = _groups_in_text(block) or _table_groups(block)
        found.append({
            "callsign": _CALLSIGN.match(block).group(1).upper(),
            "rx_freq": round(float(freq.group(1)), 5),
            "offset": _number(offset.group(1).replace(" ", "")) if offset else None,
            "color_code": int(color.group(1)) if color else None,
            "talkgroups": [[slot, tg, name] for (slot, tg), name in sorted(groups.items())],
        })
    return found


def parse_sheet(text: str) -> list[dict]:
    """The sheet's repeaters: state, town, coordinates, frequencies, color code, callsign and page."""
    rows = []
    for row in csv.DictReader(io.StringIO(text)):
        row = {(k or "").strip().upper(): (v or "").strip() for k, v in row.items()}
        call, rx, tx = row.get("CALLSIGN", "").upper(), _number(row.get("RPTR TX")), _number(row.get("RPTR RX"))
        state = _STATES.get(row.get("STATE", "").upper())
        if not call or rx is None or tx is None or not state:
            continue
        page = row.get("REPEATER PAGE", "")
        lat, lon = _number(row.get("LATITUDE (DECIMAL)")), _number(row.get("LONGITUDE (DECIMAL)"))
        rows.append({
            "callsign": call, "state": state, "city": row.get("TOWN/CITY", "").title(),
            "rx_freq": round(rx, 5), "tx_freq": round(tx, 5), "color_code": _number(row.get("COLOR")),
            "lat": lat, "lon": lon,
            # Only nedecn.org pages are ever fetched.
            "page": page if urlsplit(page).scheme == "https" and urlsplit(page).hostname == "nedecn.org" else "",
        })
    if not rows:
        raise NedecnError("NEDECN's repeater sheet had no repeaters in it, so nothing was changed.")
    return rows


def _get(client: httpx.Client, url: str) -> str:
    resp = client.get(url)
    resp.raise_for_status()
    return resp.text


def download(sleep=time.sleep, progress=lambda done, total, text, wait=0.0: None) -> list[dict]:
    """
    NEDECN's repeaters, each with the talkgroups from its page when the page lists it.
    The page decides the callsign, offset and color code; the sheet gives the place.
    """
    headers = {"User-Agent": _USER_AGENT}
    with httpx.Client(timeout=30.0, follow_redirects=True, headers=headers) as client:
        progress(0, 0, "NEDECN's repeater sheet")
        try:
            sheet = parse_sheet(_get(client, SHEET_URL))
        except httpx.HTTPError as e:
            from .fetchers import explain
            raise NedecnError(f"Could not read NEDECN's repeater sheet. {explain('Google Sheets', e)}")
        pages: dict[str, list[dict]] = {}
        urls = list(dict.fromkeys(r["page"] for r in sheet if r["page"]))
        for i, url in enumerate(urls):
            progress(i, len(urls), f"Repeater page {i + 1} of {len(urls)}")
            sleep(_PAUSE)
            try:
                pages[url] = parse_page(_get(client, url))
            except httpx.HTTPError:
                pages[url] = []  # that repeater keeps the sheet's details, without talkgroups
    rows = []
    for r in sheet:
        listed = [p for p in pages.get(r["page"], []) if abs(p["rx_freq"] - r["rx_freq"]) < 0.0006]
        page = listed[0] if listed else {}
        tx = round(r["rx_freq"] + page["offset"], 5) if page.get("offset") is not None else r["tx_freq"]
        color = page.get("color_code") if page.get("color_code") is not None else r["color_code"]
        if color is None or not in_ham_bands(r["rx_freq"], tx):
            continue
        rows.append({**r, "callsign": page.get("callsign", r["callsign"]), "tx_freq": tx, "color_code": int(color),
                     "talkgroups": page.get("talkgroups", [])})
    return rows
