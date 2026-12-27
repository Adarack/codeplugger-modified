"""
GMRS repeaters from myGMRS.com's KML export (https://mygmrs.com/reports, "Google Earth / KML"), uploaded by each user.

Each user uploads their own exports, one state a file, and only they see them (like RepeaterBook's data). The app
never downloads from myGMRS. A file has one <Placemark> per repeater: its name, a description table (Status, Updated,
Type, Owner, Frequency, Output Tone, Input Tone), the repeater's myGMRS link, the owner's notes, and a map point
(rounded by myGMRS to 2 decimals, about a kilometre). The state isn't in the file: the page takes it from the file name
(myGMRS_repeaters_MA.kml) or asks.

GMRS is not an amateur band. A GMRS transmitter must be certified for it (FCC Part 95E), and the DM-32UV is sold as an
amateur radio, so the page asks the user to confirm the channels are for listening only before a codeplug is made.
"""
from __future__ import annotations

import html
import re

MAX_BYTES = 64 * 1024 * 1024  # owners' notes can hold pictures as data: URLs (14 MB of New York's 15 MB file)
GMRS_OFFSET = 5.0  # MHz: a GMRS repeater listens 5 MHz above its output (467.xxx)
# The eight GMRS repeater outputs (FCC 95.1763: 462.550 to 462.725 MHz, 25 kHz apart)
REPEATER_OUTPUTS = tuple(round(462.550 + 0.025 * i, 3) for i in range(8))
NOTES_MAX = 500


class GmrsError(ValueError):
    """A file that can't be read as a myGMRS KML export, told to the user."""


_PLACEMARK = re.compile(r"<Placemark\b.*?</Placemark>", re.S | re.I)
_FIELD = re.compile(r"<th[^>]*>\s*([^<:]+):?\s*</th>\s*<td[^>]*>(.*?)</td>", re.S | re.I)
_TAG = re.compile(r"<[^>]+>")
_LINK = re.compile(r"https?://(?:www\.)?mygmrs\.com/repeater/(\d+)", re.I)


def _text(fragment: str) -> str:
    """Plain text of an HTML fragment: tags dropped (pictures too), entities read, spaces collapsed."""
    fragment = re.sub(r"<(?:br|/p|/li|/h\d)\b[^>]*>", " ", fragment, flags=re.I)
    return re.sub(r"\s+", " ", html.unescape(_TAG.sub("", fragment))).strip()


_PICTURE = re.compile(r"data:image/[\w.+-]+;base64,[A-Za-z0-9+/=\s]*", re.I)


def strip_pictures(text: str) -> str:
    """The export without the pictures embedded in owners' notes, which the codeplug never uses."""
    return _PICTURE.sub("", text)


def tone(text: str) -> str:
    """A myGMRS tone in the codeplug's spelling: "110.9 Hz" -> "110.9", "413 DPL" -> "D413N"; none -> "None"."""
    text = (text or "").strip()
    if m := re.fullmatch(r"(\d{2,3}\.\d)\s*Hz", text, re.I):
        return m[1]
    if m := re.fullmatch(r"(\d{3})\s*DPL(\s*I(?:nv(?:erted)?)?)?", text, re.I):
        return f"D{m[1]}{'I' if m[2] else 'N'}"
    return "None"  # "Unlisted", "No Tone", or something not understood


def parse_kml(raw: bytes) -> tuple[list[dict], int]:
    """
    The repeaters in a myGMRS KML export, and how many placemarks were left out (not a GMRS repeater output, or
    no frequency). Raises GmrsError for a file that isn't one.
    """
    if len(raw) > MAX_BYTES:
        raise GmrsError("This file is larger than 64 MB.")
    text = strip_pictures(raw.decode("utf-8", errors="replace"))
    if "<kml" not in text[:2000].lower():
        raise GmrsError("This is not a KML file. On myGMRS.com's Reports page, export the state as KML (Google Earth).")
    rows, unusable = [], 0
    for mark in _PLACEMARK.findall(text):
        name_m = re.search(r"<name>(.*?)</name>", mark, re.S | re.I)
        desc = re.search(r"<description>(.*?)</description>", mark, re.S | re.I)
        desc = desc[1] if desc else ""
        desc = re.sub(r"^\s*<!\[CDATA\[|\]\]>\s*$", "", desc.strip())
        fields = {k.strip().lower(): _text(v) for k, v in _FIELD.findall(desc)}
        freq = re.search(r"(\d{3}\.\d+)", fields.get("frequency", ""))
        rx = round(float(freq[1]), 4) if freq else 0.0
        if round(rx, 3) not in REPEATER_OUTPUTS:
            unusable += 1
            continue
        link = _LINK.search(desc)
        notes = re.sub(r"<table\b.*?</table>", " ", desc, flags=re.S | re.I)
        notes = re.sub(r"<p>\s*<strong>\s*<a [^>]*>\s*View on myGMRS\.com\s*</a>\s*</strong>\s*</p>", " ", notes,
                       flags=re.S | re.I)
        notes = _text(notes)
        point = re.search(r"<coordinates>\s*([-\d.]+)\s*,\s*([-\d.]+)", mark, re.I)
        lat = lon = None
        if point:
            lon, lat = float(point[1]), float(point[2])
            if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat, lon) == (0.0, 0.0):
                lat = lon = None
        rows.append({
            "mygmrs_id": int(link[1]) if link else None,
            "name": _text(name_m[1]) if name_m else "",
            "rx_freq": rx,
            "tx_freq": round(rx + GMRS_OFFSET, 4),
            "rx_tone": tone(fields.get("output tone", "")),  # what the repeater sends: the radio's tone squelch
            "tx_tone": tone(fields.get("input tone", "")),   # what the repeater needs: the radio sends it
            "rx_tone_text": fields.get("output tone", ""),
            "tx_tone_text": fields.get("input tone", ""),
            "status": fields.get("status", ""),
            "access": fields.get("type", ""),
            "updated": fields.get("updated", ""),
            "notes": notes[:NOTES_MAX],
            "lat": lat, "lon": lon,
        })
    if not rows and not unusable:
        raise GmrsError("No repeaters were found in this KML file. Export it from myGMRS.com's Reports page.")
    return rows, unusable


def link(mygmrs_id) -> str:
    return f"https://mygmrs.com/repeater/{mygmrs_id}" if mygmrs_id else ""
