"""
DSTARInfo's D-STAR reflector list (http://apps.dstarinfo.com/reflectors.aspx, shown framed on
www2.dstarinfo.com/reflectors.aspx): every REF reflector module with what it is used for and where it is.

The page has no API and no key. It says "Information provided for personal use only. Commercial use is
prohibited. Compilation Copyright DSTARInfo." This app is free and makes personal codeplugs, so it downloads the page
only when a user presses the button, at most once a day for everyone (fetchers.fetch_dstarinfo), and credits it.
"""
from __future__ import annotations

import html
import re

import httpx

from .dmr_networks import NetworkListError, USER_AGENT

URL = "http://apps.dstarinfo.com/reflectors.aspx"
PAGE = "http://www2.dstarinfo.com/reflectors.aspx"   # where people see it
TIMEOUT = 30.0
MAX_BYTES = 4_000_000

# Each row holds spans ListView1_ReflectorLabel_8, ListView1_UsageLabel_8, ListView1_LocationLabel_8 ...; the other row
# style names them ReflectorLabel2_1, UsageLabel0_1 ... Rows are read one <tr> at a time.
_SPAN = re.compile(r'<span[^>]*\bid="ListView1_(Reflector|Usage|Location)Label\d*_(\d+)"[^>]*>(.*?)</span>', re.S | re.I)
_ROW = re.compile(r"<tr\b(?:(?!<tr\b).)*?</tr>", re.S | re.I)   # an innermost row
_DESIGNATOR = re.compile(r"^REF(\d{3})([A-Z])$")


def _text(fragment: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()[:120]


def parse(page: str) -> list[dict]:
    """The reflector modules, in the reflector lists' shape (designator "REF001C", name, country, sponsor,
    description), REF001 to REF999 only, in the page's order."""
    out, seen = [], set()
    for row in _ROW.findall(page or ""):
        r = {field.lower(): _text(value) for field, _, value in _SPAN.findall(row)}
        designator = (r.get("reflector") or "").upper().replace(" ", "")
        m = _DESIGNATOR.match(designator)
        if not m or not 1 <= int(m.group(1)) <= 999 or designator in seen:
            continue
        seen.add(designator)
        where = r.get("location") or ""
        country = where.rsplit(",", 1)[-1].strip() if "," in where else where
        out.append({"designator": designator, "name": r.get("usage") or "", "country": country,
                    "sponsor": "DSTARInfo", "description": where})
    if not out:
        raise NetworkListError("DSTARInfo's reflector page had no reflectors this app could read. Nothing was changed.")
    return out


def download() -> list[dict]:
    """The reflector list, read from DSTARInfo's page."""
    with httpx.Client(timeout=TIMEOUT, follow_redirects=False, headers={"User-Agent": USER_AGENT}) as client:
        resp = client.get(URL)
        resp.raise_for_status()
        if len(resp.content) > MAX_BYTES:
            raise NetworkListError("DSTARInfo's reflector page was larger than expected. Nothing was changed.")
        return parse(resp.text)
