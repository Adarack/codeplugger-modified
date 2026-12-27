"""
Repeater lists the user downloaded: RepeaterBook CSV (analog) and RadioID CSV (DMR).

Files are identified by their header row, not by name. Each parser returns rows
ready for repeater_db, plus the number of rows it could not use.
"""

import csv
import html
import io
import re
import unicodedata

from . import places
from .builder import _STATE_ABBREV

MAX_BYTES = 12 * 1024 * 1024

_STATES = {name.lower(): name for name in _STATE_ABBREV}
_STATES.update({abbrev.lower(): name for name, abbrev in _STATE_ABBREV.items()})  # "MA", as RadioID's D-STAR list has
# The 2m and 70cm amateur bands. The DM-32UV tunes 136-174 and 400-480 MHz, but transmitting
# outside these bands is not allowed, so listings with an offset that leaves them are dropped.
HAM_BANDS = ((144.0, 148.0), (420.0, 450.0))
_ANALOG_BANDS = HAM_BANDS
_TALKGROUP = re.compile(
    r"(?:Time\s*Slot|TS)\s*#?\s*([12])\s*[-\u2013\u2014,:]?\s*(?:Group\s*Call|TG)\s*#?\s*(\d{1,8})\*?\s*[=\-\u2013\u2014:]?\s*([^\n]*)",
    re.I)  # NEDECN's pages use a long dash, and sometimes "8802* =" or "3181="


_NOT_A_LIST = "This is not a RepeaterBook CSV or a RadioID repeater CSV."


_BEST_EXPORT = 'On RepeaterBook\'s export page, choose "CSV" under "Maps and data" instead.'


class ListError(ValueError):
    """A problem with the file, worded for the user."""


def _number(text) -> float | None:
    try:
        value = float(str(text or "").strip())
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


def in_ham_bands(rx: float, tx: float) -> bool:
    """Both frequencies are in the 2m or 70cm amateur band."""
    return _within(rx, HAM_BANDS) and _within(tx, HAM_BANDS)


def _repeaterbook(row: dict) -> dict | None:
    raw, tone = (row["CTCSS Tones"] or "").strip(), None
    if re.fullmatch(r"\d{2,3}\.\d", raw):
        tone = raw
    elif re.fullmatch(r"\d{2,3}", raw) and re.match(r"o?D\d", row.get("Repeater Notes") or ""):
        tone = f"D{raw.zfill(3)}N"  # DCS, as the CPS writes it
    return _analog(row["Output Frequency"], row["Input Frequency"], row["Call Sign"], row["Location"],
                   row["State"], row.get("Country"), tone)


def _repeaterbook_modes(row: dict) -> dict | None:
    """RepeaterBook's "CSV" export, the only one with a Modes column. Digital-only repeaters have no talkgroups here, so skip them."""
    if "FM" not in (row["Modes"] or "").split():
        return None
    return _analog(row["Output Freq"], row["Input Freq"], row["Call"], row["Location"], row["State"], "",
                   _tone(row["Uplink Tone"]))


def _tone(value) -> str | None:
    """"100.0" or "D023" as the CPS writes it; None for carrier squelch or anything else."""
    raw = str(value or "").strip().upper()
    if re.fullmatch(r"D\d{2,3}", raw):
        return f"D{raw[1:].zfill(3)}N"
    if re.fullmatch(r"\d{2,3}(\.\d+)?", raw) and 60 <= float(raw) <= 260:
        return f"{float(raw):.1f}"
    return None


def repeaterbook_api_row(r: dict, state: str) -> dict | None:
    """One result from the RepeaterBook export API."""
    row = _analog(r.get("Frequency"), r.get("Input Freq"), r.get("Callsign"), r.get("Nearest City"),
                  state, r.get("Country"), _tone(r.get("PL")), r.get("Lat"), r.get("Long"))
    if row:
        row["details"] = repeaterbook_details(r)
    return row


# The rest of what RepeaterBook lists for a repeater, kept only because CodePlugger shows or uses each of these (its
# terms allow the minimum the workflow needs) and deleted with the repeater after 24 hours. JSON keys, with the
# spellings its API page uses as well.
_RB_DETAILS = {
    "rx_tone": ("TSQ", "PL/CTCSS TSQ Downlink"),           # the tone the repeater sends: receive tone squelch
    "use": ("Use", "Use/Membership"),                        # OPEN, CLOSED or PRIVATE
    "landmark": ("Landmark",),
    "notes": ("Notes",),
    "last_update": ("Last Update", "Last Updated"),
    "rb_id": ("Rptr ID", "Repeater ID"),                     # for the link to its RepeaterBook page
    "rb_state_id": ("State ID", "State ID (FIPS)"),
}
_RB_EMCOMM = {"ARES": ("ARES",), "RACES": ("RACES",), "SKYWARN": ("SKYWARN", "Skywarn"), "CANWARN": ("CANWARN", "Canwarn"),
              "Emergency power": ("Emergency Power", "Emergency power")}
_RB_NODES = {"EchoLink": ("EchoLink Node", "Echolink Node"), "AllStar": ("AllStar Node", "Allstar Node"),
             "IRLP": ("IRLP Node",), "WIRES": ("Wires Node", "WIRES Node", "WIRES-X Node")}
_NOT = ("", "no", "0", "false", "n", "none", "unknown", "null")


def repeaterbook_details(r: dict) -> dict:
    """What CodePlugger shows of a RepeaterBook result beyond the channel itself; only what it lists."""
    out = {k: _first(r, names)[:300] for k, names in _RB_DETAILS.items()}
    out["rx_tone"] = _tone(out["rx_tone"]) or ""
    out["use"] = out["use"].upper()[:12]
    out["emcomm"] = [name for name, keys in _RB_EMCOMM.items() if _first(r, keys).lower() not in _NOT]
    out["nodes"] = {name: _first(r, keys)[:12] for name, keys in _RB_NODES.items() if _first(r, keys).lower() not in _NOT}
    return {k: v for k, v in out.items() if v}


def repeaterbook_link(details: dict) -> str:
    """The repeater's RepeaterBook page, which its API page asks apps to link to where they can."""
    rid, sid = str(details.get("rb_id") or ""), str(details.get("rb_state_id") or "")
    if not rid.isdigit() or not sid.isdigit():
        return ""
    return f"https://www.repeaterbook.com/repeaters/details.php?state_id={sid}&ID={rid}"


# RepeaterBook's API names its digital fields in words. The first spelling of each is the one its export answers used
# on 2026-12-27 (site_fields): "DMR", "DMR Color Code", "DMR ID", "APCO P-25", "P-25 NAC", "NXDN", "System Fusion",
# "D-Star", "M17", "M17 CAN". It lists no NXDN RAN, YSF DG-ID or D-STAR module; those spellings are guesses kept in
# case it adds them. A value counts as yes when it is "Yes" or 1.
_RB_MODES = {  # mode -> (fields that say the repeater has it, {setting: fields})
    "DMR":  (("DMR", "DMR Capable"), {"color_code": ("DMR Color Code", "DMR CC", "Color Code"), "dmr_id": ("DMR ID",)}),
    "P25":  (("APCO P-25", "APCO P25", "P-25", "P25", "P-25 Capable", "P25 Capable"), {"nac": ("P-25 NAC", "P25 NAC", "NAC")}),
    "NXDN": (("NXDN", "NXDN Capable"), {"ran": ("NXDN RAN", "RAN")}),
    "YSF":  (("System Fusion", "YSF", "Yaesu System Fusion", "Yaesu System Fusion Capable"),
             {"dgid_up": ("YSF DG ID Uplink", "YSF DG-ID Uplink", "YSF Digital ID Uplink"),
              "dgid_down": ("YSF DG ID Downlink", "YSF DG-ID Downlink", "YSF Digital ID Downlink"),
              "dsc": ("YSF DSC",)}),
    "DSTAR": (("D-Star", "D-STAR", "DStar", "D-Star Capable"), {}),
    "M17":  (("M17", "M17 Capable"), {"can": ("M17 CAN", "CAN")}),
}


def _yes(value) -> bool:
    return str(value).strip().lower() in ("yes", "1", "true", "y")


def _first(r: dict, names) -> str:
    for name in names:
        if r.get(name) not in (None, ""):
            return str(r[name]).strip()
    return ""


def repeaterbook_digital_rows(r: dict, state: str) -> list[dict]:
    """One row per digital mode a RepeaterBook API result has (DMR, P25, NXDN, YSF, D-STAR, M17), on-air only."""
    if "off" in str(r.get("Operational Status", "")).lower():
        return []
    rx, tx, call = _number(r.get("Frequency")), _number(r.get("Input Freq")), _text(r.get("Callsign")).upper()
    if rx is None or tx is None or not call or not _state(state) or not in_ham_bands(rx, tx):
        return []
    base = {"callsign": call, "city": _text((r.get("Nearest City") or "").split(",")[0]), "state": _state(state),
            "country": _text(r.get("Country")), "rx_freq": rx, "tx_freq": tx, **_where(r.get("Lat"), r.get("Long"))}
    out = []
    details = repeaterbook_details(r)
    for mode, (flags, settings) in _RB_MODES.items():
        if not any(_yes(r.get(f)) for f in flags):
            continue
        values = {k: _first(r, names) for k, names in settings.items()}
        if mode == "DMR":
            cc = values.get("color_code", "")
            values["color_code"] = int(cc) if cc.isdigit() and int(cc) <= 15 else None
        out.append({**base, "mode": mode, "settings": values, "details": {} if mode == "DMR" else details})
    return out


def _where(lat, lon) -> dict:
    """A repeater's own coordinates, when the list has usable ones."""
    found = places.coordinates(lat, lon)
    return {"lat": found[0] if found else None, "lon": found[1] if found else None}


def _analog(rx, tx, call, city, state, country, tone, lat=None, lon=None) -> dict | None:
    rx, tx = _number(rx), _number(tx)
    call, state = _text(call).upper(), _state(state)
    if rx is None or tx is None or not call or not state:
        return None
    if not (_within(rx, _ANALOG_BANDS) and _within(tx, _ANALOG_BANDS)):
        return None
    return {"callsign": call, "city": _text((city or "").split(",")[0]), "state": state,
            "country": _text(country), "rx_freq": rx, "tx_freq": tx, "ctcss_encode": tone, **_where(lat, lon)}


def _groups_in_text(text) -> dict:
    """Talkgroups from free text such as "Time Slot #1 - Group Call 3 = North America"."""
    details = re.sub(r"<br\s*/?>", "\n", text or "", flags=re.I)
    details = html.unescape(re.sub(r"<[^>]+>", "", details))
    groups = {}
    for slot, tg, label in _TALKGROUP.findall(details):
        label = re.split(r"\(|\*|\bPTT\b", label)[0].strip(" -=")
        groups.setdefault((int(slot), int(tg)), _text(label))
    return groups


def _radioid(row: dict) -> dict | None:
    if (row.get("Type") or "DMR") != "DMR":
        return None
    groups = _groups_in_text(row.get("Details"))
    return _dmr(row["Frequency"], row["Offset"], row["Access"], row["Callsign"], row["City"],
                row["State / Province"], row.get("Country"), "", groups, row.get("Latitude"), row.get("Longitude"))


def radioid_row(r: dict) -> dict | None:
    """One repeater from RadioID's rptrs.json."""
    groups = {}
    for tg in r.get("talkgroups") or []:
        slot, number = str(tg.get("timeslot")), str(tg.get("talkgroup"))
        if slot in ("1", "2") and number.isdigit():
            groups.setdefault((int(slot), int(number)), _text(tg.get("description")))
    groups = groups or _groups_in_text(r.get("map_info"))  # some owners only describe them
    return _dmr(r.get("frequency"), r.get("offset"), r.get("color_code"), r.get("callsign"), r.get("city"),
                r.get("state"), r.get("country"), r.get("ipsc_network"), groups)


# RadioID's P25, NXDN and D-STAR lists: each mode's own setting, by the names its files are expected to use
_RADIOID_SETTINGS = {"P25": {"nac": ("nac", "p25_nac", "NAC")}, "NXDN": {"ran": ("ran", "nxdn_ran", "RAN")},
                     "DSTAR": {"module": ("module", "dstar_module", "modules")}}


def radioid_other_row(r: dict, mode: str) -> dict | None:
    """One repeater from RadioID's p25_repeaters.json, nxdn_repeaters.json or dstar_repeaters.json."""
    # D-STAR: "callsign" is "W1ABC B" (the module); "system_callsign" is the repeater's own call
    call = _text(r.get("system_callsign") or (str(r.get("callsign") or "").split() or [""])[0]).upper()
    rx, offset = _number(r.get("frequency")), _number(r.get("offset"))
    if rx is None or offset is None or not call:
        return None
    tx = round(rx + offset, 5)
    if not in_ham_bands(rx, tx) or not _state(r.get("state")):
        return None
    settings = {k: _first(r, names)[:12] for k, names in _RADIOID_SETTINGS[mode].items()}
    if mode == "DSTAR":  # a module letter, A-Z
        m = settings["module"].strip().upper()
        settings["module"] = m[0] if m[:1].isalpha() and m[:1].isascii() else ""
    else:  # P25 and NXDN: the first talk group the owner lists, for the channel
        groups = r.get("talkgroups") if isinstance(r.get("talkgroups"), list) else []
        first = next((str(g.get("talkgroup")) for g in groups if isinstance(g, dict)
                      and str(g.get("talkgroup", "")).isdigit() and 1 <= int(g["talkgroup"]) <= 65519), "")
        settings["tg"] = first
    return {"callsign": call, "city": _text((r.get("city") or "").split(",")[0]), "state": _state(r.get("state")),
            "country": _text(r.get("country")), "rx_freq": rx, "tx_freq": tx, "mode": mode,
            "settings": {k: v for k, v in settings.items() if v}, **_where(r.get("lat"), r.get("lng") or r.get("lon"))}


def _dmr(rx, offset, color, call, city, state, country, network, groups, lat=None, lon=None) -> dict | None:
    rx, offset, call = _number(rx), _number(offset), _text(call).upper()
    color = "" if color is None else str(color).strip()
    if rx is None or offset is None or not call or not (color.isdigit() and int(color) <= 15):
        return None
    tx = round(rx + offset, 5)
    if not in_ham_bands(rx, tx):
        return None
    return {"callsign": call, "city": _text((city or "").split(",")[0]), "state": _state(state),
            "country": _text(country), "network": _text(network), "rx_freq": rx, "tx_freq": tx,
            "color_code": int(color),
            "talkgroups": [[slot, tg, label] for (slot, tg), label in groups.items() if tg], **_where(lat, lon)}


def contact_row(r: dict) -> dict | None:
    """One person from RadioID's user.csv, in the plain text the radio can show."""
    def plain(value):
        return _text(unicodedata.normalize("NFKD", value or "").encode("ascii", "ignore").decode())
    number, call = r["RADIO_ID"].strip(), plain(r["CALLSIGN"]).upper()
    if not (number.isdigit() and 0 < int(number) < 2 ** 24) or not call:
        return None
    return {"radio_id": int(number), "callsign": call, "name": plain(f'{r["FIRST_NAME"]} {r["LAST_NAME"]}'),
            "city": plain(r["CITY"]), "state": plain(r["STATE"]), "country": plain(r["COUNTRY"])}


# (kind, columns that identify the file, row parser)
_LAYOUTS = (
    ("repeaterbook", {"Output Freq", "Input Freq", "Uplink Tone", "Call", "Location", "State", "Modes"}, _repeaterbook_modes),
    ("repeaterbook", {"Output Frequency", "Input Frequency", "Call Sign", "CTCSS Tones", "State", "Location"}, _repeaterbook),
    ("radioid", {"Callsign", "City", "State / Province", "Frequency", "Offset", "Access"}, _radioid),
)


def parse(raw: bytes) -> tuple[str, list[dict], int, str]:
    """Return (kind, rows, number of unusable rows, warning or "")."""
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
                            + _BEST_EXPORT)
        kind, parse_row = next(((k, f) for k, need, f in _LAYOUTS if need <= columns), (None, None))
        if kind is None:
            raise ListError(_NOT_A_LIST)
        rows, unusable = [], 0
        for row in reader:
            parsed = parse_row(row)
            if parsed:
                rows.append(parsed)
            else:
                unusable += 1
    except csv.Error as e:
        raise ListError(f"This file could not be read as CSV ({e}).") from e
    if not rows:
        raise ListError("No usable repeaters were found in this file.")
    warning = ""
    if parse_row is _repeaterbook:
        toneless = sum(not r["ctcss_encode"] for r in rows)
        warning = ("This is RepeaterBook's Travel Plus export, which does not say which repeaters are digital only, so some "
                   f"may be saved as analog by mistake. Check the ones without a tone ({toneless} in this file). "
                   + _BEST_EXPORT)
    return kind, rows, unusable, warning
