"""
Repeater lists the user downloaded: RepeaterBook CSV (analog) and RadioID CSV (DMR).

Files are identified by their header row, not by name. Each parser returns rows
ready for repeater_db, plus the number of rows it could not use.
"""

import csv
import html
import io
import re

from .builder import _STATE_ABBREV

MAX_BYTES = 12 * 1024 * 1024

_STATES = {name.lower(): name for name in _STATE_ABBREV}
_ANALOG_BANDS = ((144.0, 148.0), (420.0, 450.0))   # what the analog search offers
_RADIO_BANDS = ((136.0, 174.0), (400.0, 480.0))    # what the DM-32UV can tune
_TALKGROUP = re.compile(
    r"(?:Time\s*Slot|TS)\s*#?\s*([12])\s*[-,:]?\s*(?:Group\s*Call|TG)\s*#?\s*(\d{1,8})\s*[=-]?\s*([^\n]*)", re.I)


_NOT_A_LIST = "This is not a RepeaterBook CSV or a RadioID repeater CSV."


class ListError(ValueError):
    """A problem with the file, worded for the user."""


def _number(text) -> float | None:
    try:
        value = float((text or "").strip())
    except ValueError:
        return None
    return value if 0 < abs(value) < 10000 or value == 0 else None


def _text(value) -> str:
    """Plain text without the separators used in the CPS files."""
    return " ".join(re.sub(r'[^ -~]|[|,"]', " ", value or "").split())


def _state(value) -> str:
    name = _text(value)
    return _STATES.get(name.lower(), name.title())


def _within(freq: float, bands) -> bool:
    return any(lo <= freq <= hi for lo, hi in bands)


def _repeaterbook(row: dict) -> dict | None:
    rx, tx = _number(row["Output Frequency"]), _number(row["Input Frequency"])
    call, state = _text(row["Call Sign"]).upper(), _state(row["State"])
    if rx is None or tx is None or not call or not state:
        return None
    if not (_within(rx, _ANALOG_BANDS) and _within(tx, _ANALOG_BANDS)):
        return None
    raw, tone = (row["CTCSS Tones"] or "").strip(), None
    if re.fullmatch(r"\d{2,3}\.\d", raw):
        tone = raw
    elif re.fullmatch(r"\d{2,3}", raw) and re.match(r"o?D\d", row.get("Repeater Notes") or ""):
        tone = f"D{raw.zfill(3)}N"  # DCS, as the CPS writes it
    return {"callsign": call, "city": _text((row["Location"] or "").split(",")[0]), "state": state,
            "country": _text(row.get("Country")), "rx_freq": rx, "tx_freq": tx, "ctcss_encode": tone}


def _radioid(row: dict) -> dict | None:
    rx, offset = _number(row["Frequency"]), _number(row["Offset"])
    color, call = (row["Access"] or "").strip(), _text(row["Callsign"]).upper()
    if (row.get("Type") or "DMR") != "DMR" or rx is None or offset is None or not call:
        return None
    if not (color.isdigit() and int(color) <= 15):
        return None
    tx = round(rx + offset, 5)
    if not (_within(rx, _RADIO_BANDS) and _within(tx, _RADIO_BANDS)):
        return None
    details = re.sub(r"<br\s*/?>", "\n", row.get("Details") or "", flags=re.I)
    details = html.unescape(re.sub(r"<[^>]+>", "", details))
    groups = {}
    for slot, tg, label in _TALKGROUP.findall(details):
        label = re.split(r"\(|\*|\bPTT\b", label)[0].strip(" -=")
        groups.setdefault((int(slot), int(tg)), _text(label))
    return {"callsign": call, "city": _text((row["City"] or "").split(",")[0]),
            "state": _state(row["State / Province"]), "country": _text(row.get("Country")),
            "rx_freq": rx, "tx_freq": tx, "color_code": int(color),
            "talkgroups": [[slot, tg, label] for (slot, tg), label in groups.items() if tg]}


_KINDS = {
    "repeaterbook": ({"Output Frequency", "Input Frequency", "Call Sign", "CTCSS Tones", "State", "Location"}, _repeaterbook),
    "radioid": ({"Callsign", "City", "State / Province", "Frequency", "Offset", "Access"}, _radioid),
}


def parse(raw: bytes) -> tuple[str, list[dict], int]:
    """Return (kind, rows, number of unusable rows)."""
    if b"\0" in raw:  # not text; Python versions disagree on how csv treats this
        raise ListError(_NOT_A_LIST)
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
    reader = csv.DictReader(io.StringIO(text, newline=""), restval="")
    try:
        columns = set(reader.fieldnames or [])
        if {"Location", "Duplex", "rToneFreq"} <= columns:
            raise ListError("This is a CHIRP file, which does not say which state a repeater is in. "
                            "Use RepeaterBook's plain CSV export instead.")
        kind = next((k for k, (need, _) in _KINDS.items() if need <= columns), None)
        if kind is None:
            raise ListError(_NOT_A_LIST)
        rows, unusable = [], 0
        for row in reader:
            parsed = _KINDS[kind][1](row)
            if parsed:
                rows.append(parsed)
            else:
                unusable += 1
    except csv.Error as e:
        raise ListError(f"This file could not be read as CSV ({e}).") from e
    if not rows:
        raise ListError("No usable repeaters were found in this file.")
    return kind, rows, unusable
