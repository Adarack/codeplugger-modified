"""
CSV export for the Baofeng DM-32UV CPS.

Column headers and value formats are taken directly from working codeplug
imports. Four files are generated:
    talk_groups.csv         — Talk Groups list (TX Contact references these by name)
    rx_group_lists.csv      — Digital RX Group Lists
    channels.csv            — Channels
    zones.csv               — Zones

Optional:
    digital_contacts.csv    — people by DMR ID, so the radio can show who is talking

Talkgroups belong in talk_groups.csv, not digital_contacts.csv.
"""

import csv
import io
import json
import re
import unicodedata
import zipfile
from collections import Counter
from .builder import callsign_name
from .models import Channel, Codeplug, Contact, RXGroup, Zone


# ---------------------------------------------------------------------------
# Column definitions (exact header strings expected by DM-32UV CPS)
# ---------------------------------------------------------------------------

# Talk Groups: No., Name, ID, Type
# The Name field MUST exactly match the TX Contact field in channels.csv.
TALK_GROUP_HEADERS = ["No.", "Name", "ID", "Type"]

# Radio ID table.  The channel "DMR ID" column is a NAME reference into this
# table (it is not the numeric ID), so every name used by a channel must appear
# here or the CPS leaves the channel unbound.
DMR_ID_HEADERS = ["No.", "Radio ID", "Radio Name"]

# Digital Contacts (personal address book), only written when the user asks for it.
CONTACTS_HEADERS = [
    "No.", "ID", "Repeater", "Name", "City", "Province", "Country",
    "Remark", "Type", "Alert Call",
]

# RX groups: No., RX Group Name, Contact Members (pipe-separated — same pattern as zones)
# The CPS expects 3 columns, NOT one column per contact. The old 34-column format
# was wrong and caused import failures.
RX_GROUP_MAX_CONTACTS = 32
# Digital contacts the DM-32UV takes from a CSV import (Baofeng's listing; 800 when typed in by hand)
FACTORY_CONTACTS = 50_000
RX_GROUP_HEADERS = ["No.", "RX Group Name", "Contact Members"]

CHANNEL_HEADERS = [
    "No.", "Channel Name", "Channel Type",
    "RX Frequency[MHz]", "TX Frequency[MHz]",
    "Power", "Band Width", "Scan List",
    "TX Admit", "Emergency System", "Squelch Level",
    "APRS Report Type", "Forbid TX", "APRS Receive",
    "Forbid Talkaround", "Auto Scan", "Lone Work",
    "Emergency Indicator", "Emergency ACK",
    "Analog APRS PTT Mode", "Digital APRS PTT Mode",
    "TX Contact", "RX Group List",
    "Color Code", "Time Slot",
    "Encryption", "Encryption ID", "APRS Report Channel",
    "Direct Dual Mode", "Private Confirm", "Short Data Confirm",
    "DMR ID",
    "CTC/DCS Decode", "CTC/DCS Encode",
    "Scramble", "RX Squelch Mode", "Signaling Type",
    "PTT ID", "VOX Function", "PTT ID Display",
]

ZONE_MAX_CHANNELS = 64
ZONE_HEADERS = ["No.", "Zone Name", "Channel Members"]


# ---------------------------------------------------------------------------
# Row builders
# ---------------------------------------------------------------------------

def _talk_group_row(no: int, c: Contact) -> list:
    """Row for Talk Groups.csv: No., Name, ID, Type."""
    return [no, c.name, c.dmr_id, c.call_type]


def _contact_row(no: int, p: dict) -> list:
    """Row in the layout the CPS itself exports: the callsign goes under "Repeater", 16 characters at most."""
    return [no, p["radio_id"], *(str(p[k] or "")[:16].strip() for k in ("callsign", "name", "city", "state", "country")),
            "", "Private Call", 0]


def _rx_group_row(no: int, g: RXGroup) -> list:
    members = "|".join(g.contacts[:RX_GROUP_MAX_CONTACTS])
    return [no, g.name, members]


def _channel_row(no: int, ch: Channel) -> list:
    if ch.channel_type == "Digital":
        return _digital_channel_row(no, ch)
    else:
        return _analog_channel_row(no, ch)


def _digital_channel_row(no: int, ch: Channel) -> list:
    return [
        no,
        ch.name,
        "Digital",
        f"{ch.rx_freq:.5f}",
        f"{ch.tx_freq:.5f}",
        ch.power,
        "12.5KHz",
        "None",                         # Scan List
        ch.tx_admit,                    # Channel Idle / Allow TX
        "None",                         # Emergency System
        ch.squelch,
        "Digital",                      # APRS Report Type
        1 if ch.rx_only else 0,         # Forbid TX
        1,                              # APRS Receive
        0,                              # Forbid Talkaround
        0,                              # Auto Scan
        0,                              # Lone Work
        0,                              # Emergency Indicator
        0,                              # Emergency ACK
        0,                              # Analog APRS PTT Mode
        0,                              # Digital APRS PTT Mode
        ch.tx_contact,
        ch.rx_group,
        ch.color_code,
        f"Slot {ch.timeslot}",
        0,                              # Encryption
        "None",                         # Encryption ID
        1,                              # APRS Report Channel
        0,                              # Direct Dual Mode
        0,                              # Private Confirm
        0,                              # Short Data Confirm
        ch.dmr_id,
        "None",                         # CTC/DCS Decode
        "None",                         # CTC/DCS Encode
        "None",                         # Scramble
        "Carrier/CTC",                  # RX Squelch Mode
        "None",                         # Signaling Type
        "OFF",                          # PTT ID
        0,                              # VOX Function
        0,                              # PTT ID Display
    ]


def _analog_channel_row(no: int, ch: Channel) -> list:
    return [
        no,
        ch.name,
        "Analog",
        f"{ch.rx_freq:.5f}",
        f"{ch.tx_freq:.5f}",
        ch.power,
        "12.5KHz" if ch.narrow else "25KHz",
        "None",
        "Allow TX",
        "None",
        3,                              # Squelch
        "Off",                          # APRS Report Type
        1 if ch.rx_only else 0,         # Forbid TX
        0,                              # APRS Receive — off for analog
        0,                              # Forbid Talkaround
        0,
        0,
        0,
        0,
        0,
        0,
        "None",                         # TX Contact
        "None",                         # RX Group List
        0,                              # Color Code — unused for analog
        "Slot 1",
        0,
        "None",
        1,
        0,
        0,
        0,
        ch.dmr_id,
        ch.ctcss_decode,
        ch.ctcss_encode,
        "None",
        "Carrier/CTC",
        "None",
        "OFF",
        0,
        0,
    ]


def _zone_row(no: int, z: Zone) -> list:
    members = "|".join(z.channels[:ZONE_MAX_CHANNELS])
    return [no, z.name, members]


# ---------------------------------------------------------------------------
# Public export functions
# ---------------------------------------------------------------------------

def write_talk_groups_csv(codeplug: Codeplug) -> str:
    """Return Talk Groups.csv content (the file the CPS uses for TX Contact lookups)."""
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(TALK_GROUP_HEADERS)
    # Alphabetical. Channels and RX groups refer to talkgroups by name, so the order is free.
    for i, c in enumerate(sorted(codeplug.contacts, key=lambda c: (c.name.casefold(), c.dmr_id)), 1):
        w.writerow(_talk_group_row(i, c))
    return buf.getvalue()


def write_contacts_csv(codeplug: Codeplug) -> str:
    """Return Digital Contacts.csv content (personal address book).  Not used by default."""
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(CONTACTS_HEADERS)
    for i, p in enumerate(codeplug.address_book, 1):
        w.writerow(_contact_row(i, p))
    return buf.getvalue()


def write_dmr_id_csv(codeplug: Codeplug) -> str:
    """
    Return DMR-ID.csv content — the radio's own Radio ID table.

    A stock CPS document ships placeholder rows ("Radio 1", "Radio 2", ...).
    Channels reference a radio by *name*, so without this file every channel
    generated here points at a name the CPS has never heard of.
    """
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(DMR_ID_HEADERS)
    w.writerow([1, codeplug.radio_id, codeplug.radio_name])
    return buf.getvalue()


def write_rx_groups_csv(codeplug: Codeplug) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(RX_GROUP_HEADERS)
    for i, g in enumerate(codeplug.rx_groups, 1):
        w.writerow(_rx_group_row(i, g))
    return buf.getvalue()


def write_channels_csv(codeplug: Codeplug) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(CHANNEL_HEADERS)
    for i, ch in enumerate(codeplug.channels, 1):
        w.writerow(_channel_row(i, ch))
    return buf.getvalue()


def write_zones_csv(codeplug: Codeplug) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(ZONE_HEADERS)
    for i, z in enumerate(codeplug.zones, 1):
        w.writerow(_zone_row(i, z))
    return buf.getvalue()


def _left_out(codeplug: Codeplug, limit: int) -> str:
    """A README line when more people were chosen than the radio holds."""
    if not codeplug.address_book_left_out:
        return ""
    return (f"\n  {codeplug.address_book_left_out:,} more people were chosen, but the radio holds {limit:,}: the ones"
            f"\n  kept are those in your states first, then your country, then your continent.")


def write_readme(codeplug: Codeplug) -> str:
    """The factory CPS README, with the codeplug's own notes (such as talkgroups left out) before FILE CONTENTS."""
    text = _factory_readme(codeplug)
    if codeplug.notes:
        notes = "NOTES\n-----\n" + "\n".join("- " + n for n in codeplug.notes) + "\n\n\n"
        text = text.replace("FILE CONTENTS\n", notes + "FILE CONTENTS\n", 1)
    return text.rstrip("\n") + "\n" + codeplug.details_section()


def _factory_readme(codeplug: Codeplug) -> str:
    # Number the steps from the files actually shipped, so the list never
    # references a file that was omitted.
    import_as = {
        "dmr_id.csv":          'DMR ID  (or "Radio ID")',
        "talk_groups.csv":     "Talk Groups",
        "rx_group_lists.csv":  "Digital RX Group Lists",
        "channels.csv":        "Channels",
        "zones.csv":           "Zones",
        "digital_contacts.csv": "Digital Contacts  (optional)",
    }
    order = [f for f in build_file_map(codeplug)]
    import_order = "\n".join(
        f"{i}. {name:<21} Import as: {import_as[name]}"
        for i, name in enumerate(order, 1)
    )
    contacts_note = f"""
digital_contacts.csv
  {len(codeplug.address_book):,} people by DMR ID, so the radio can show who is talking.  No channel
  needs it.  Importing it may replace the contact list in your CPS file.{_left_out(codeplug, FACTORY_CONTACTS)}
  Callsign data from RadioID.net: https://radioid.net/
""" if codeplug.address_book else ""
    return f"""\
CodePlugger Modified — DM-32UV Codeplug Import Instructions
===========================================================

Import these files in the exact order below.  The CPS joins them by NAME, not
by row number, so a file imported out of order leaves everything that depends
on it pointing at nothing — TX Contact goes blank and zones fill up with
"Null Ch." entries.


IMPORT ORDER
------------
{import_order}


READ THIS IF YOU SEE "Null Ch."
--------------------------------
"Null Ch." means the CPS could not bind a channel, so the zone slot stayed
empty.  On this radio the usual cause is the Radio ID table.

The "DMR ID" column on every channel is a NAME pointing into the radio's
Radio ID list — it is not the numeric DMR ID.  A factory-fresh CPS document
has placeholder names there ("Radio 1", "Radio 2", ...), so a channel asking
for "{codeplug.radio_name}" matches nothing and never binds.

dmr_id.csv supplies that entry:

    No.,Radio ID,Radio Name
    1,{codeplug.radio_id},{codeplug.radio_name}

Import it FIRST.  If your CPS build has no DMR ID import option, open the
Radio ID / DMR ID list by hand and set entry 1 to:

    Radio ID:   {codeplug.radio_id}
    Radio Name: {codeplug.radio_name}

then re-import channels.csv and zones.csv.


FILE CONTENTS
-------------
dmr_id.csv
  Your radio's own DMR ID, and the name every channel references.

talk_groups.csv
  All talkgroups used by channels in this codeplug.  The TX Contact field on
  each channel references these entries by name — import this before
  channels.csv or every TX Contact will be blank.

channels.csv
  One channel per talkgroup per repeater, plus a Hotspot zone if selected.
  Each repeater zone includes an automatic TG 4000 Disconnect channel.

zones.csv
  One zone per repeater plus a Hotspot zone.  Zones reference channels by
  name, so channels.csv must be imported first.
{contacts_note}

RECOMMENDED CPS SETTINGS (Radio Settings tab)
----------------------------------------------
  GroupCall Match    Off   (hear all group calls on matching freq/CC/slot)
  PrivateCall Match  On    (only respond to calls addressed to your DMR ID)


NOTES
-----
- Parrot (TG 9990 / TG 310997) channels are set to Private Call type.
  Parrot will NOT respond if called as a Group Call.
- TG 4000 (Disconnect, labeled "Disc" in channel names, NOT Discovery)
  disconnects the repeater or hotspot from its current reflector or talkgroup.
  Useful after a linked QSO.
- Verify all frequencies, offsets, and color codes against current
  repeater listings before transmitting.  Repeater data comes from
  RadioID.net and may not reflect recent changes.
- BrandMeister-verified repeaters were cross-checked against the
  BrandMeister device registry at time of generation.


----------------------------------------------------------------
TERMS OF USE / DISCLAIMER

By using this codeplug you acknowledge and agree to the following:

USE AT YOUR OWN RISK.  This software generates codeplug files based on
publicly available repeater data.  The generated files are provided "as
is" without warranty of any kind.

REVIEW REQUIRED.  You are solely responsible for carefully reviewing the
generated codeplug before importing it into your radio.  Verify
frequencies, offsets, color codes, talkgroups, and all other parameters.

NO LIABILITY.  You release James Dawdy (KQ9I), the website host, and any
related entity from any and all liability, claims, damages, or losses
arising from or related to the use of this software, the generated
codeplug files, or any damage to your radio or other equipment.

COMPLIANCE.  You are responsible for ensuring your radio programming
complies with all applicable laws, regulations, and license conditions
in your jurisdiction.

Generated by CodePlugger Modified, based on CODEPLUGGER
© 2026 James Dawdy, KQ9I (MIT License)
----------------------------------------------------------------
"""


def build_file_map(codeplug: Codeplug) -> dict[str, str]:
    """
    Return {filename: content} in import order.

    rx_group_lists.csv is omitted when no RX groups were generated — importing
    a header-only file asks the CPS to apply an empty table, which is a
    pointless risk when there is nothing to apply.
    """
    files = {"dmr_id.csv": write_dmr_id_csv(codeplug)}
    if codeplug.contacts:  # an analog-only codeplug has none, and an empty file would clear the CPS's list
        files["talk_groups.csv"] = write_talk_groups_csv(codeplug)
    if codeplug.rx_groups:
        files["rx_group_lists.csv"] = write_rx_groups_csv(codeplug)
    files["channels.csv"] = write_channels_csv(codeplug)
    files["zones.csv"]    = write_zones_csv(codeplug)
    if codeplug.address_book:
        files["digital_contacts.csv"] = write_contacts_csv(codeplug)
    return files


APP_CREDIT = """
Made with CodePlugger Modified:
https://github.com/Adarack/codeplugger-modified
Based on CODEPLUGGER by James Dawdy, KQ9I:
https://github.com/jimdawdy-hub/codeplugger
"""

# Every source of data the app uses, credited in every README whether this codeplug used it or not.
# A new source must be added here: tests/test_wavex.py checks each download the app offers has one.
DATA_CREDITS = {
    "radioid": "DMR, P25, NXDN and D-STAR repeaters, and DMR and NXDN ID contacts: RadioID.net.\nhttps://radioid.net/",
    "repeaterbook": "Analog repeaters: Data courtesy of RepeaterBook.com.\nhttps://www.repeaterbook.com/",
    "nedecn": "NEDECN repeaters and talkgroups: from the New England Digital Emergency\n"
              "Communications Network's repeater list and repeater pages.\nhttps://nedecn.org/",
    "brandmeister": "Talkgroup names and hotspot talkgroups: BrandMeister.\nhttps://brandmeister.network/",
    "dvref": "Reflector and talkgroup data provided by DVRef - https://dvref.com/\n"
             "(CC BY 4.0). Talkgroup names were shortened to fit the radio. DVRef does not\n"
             "endorse this project.",
    "tgif": "TGIF talkgroups: from TGIF Network's public talkgroup list.\nhttps://tgif.network/talkgroups.php",
    "freestar": "SystemX talkgroups and FreeSTAR's NXDN, P25, YSF and M17 destinations: from the\n"
                "FreeSTAR Network API (GPL-3.0-or-later). Names were shortened to fit the radio.\n"
                "https://freestar.network/services/",
    "dstarinfo": "D-STAR reflectors and what each module is used for: from DSTARInfo's reflector\n"
                 "list, for personal use (Compilation Copyright DSTARInfo).\n"
                 "http://www2.dstarinfo.com/reflectors.aspx",
    "mygmrs": "GMRS repeaters: from the myGMRS.com exports you uploaded yourself.\n"
              "https://mygmrs.com/",
    "radioreference": "Scanner frequencies (receive only): from the RadioReference.com Database,\n"
                      "downloaded with your own RadioReference Premium login. https://www.radioreference.com/",
    "wpsd": "Hotspot frequencies, dial prefixes and modes: read from your own WPSD hotspot's\n"
            "API when you asked. https://wpsd.radio/",
    "census": "Town locations for distances: US Census Bureau Gazetteer files.\n"
              "https://www.census.gov/geographies/reference-files/time-series/geo/gazetteer-files.html",
}


def _with_credits(readme: str) -> str:
    """The README with its CREDITS section: this app and the original, then every data source."""
    parts = [APP_CREDIT.strip("\n"), *DATA_CREDITS.values()]
    return readme.rstrip("\n") + "\n\n\nCREDITS\n-------\n" + "\n\n".join(parts) + "\n"


def write_zip(codeplug: Codeplug, generated: str = "") -> bytes:
    """Return a ZIP archive containing the CSV files plus a README, dated when generated is given."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        readme = write_readme(codeplug)
        if generated:
            first, _, rest = readme.partition("\n")
            readme = f"{first}\nGenerated {generated}\n{rest}"
        readme = _with_credits(readme)
        zf.writestr("README.txt", readme)
        for fname, content in build_file_map(codeplug).items():
            zf.writestr(fname, content)
    return buf.getvalue()


def write_to_directory(codeplug: Codeplug, directory: str) -> None:
    """Write the CSV files into a local directory."""
    import os
    os.makedirs(directory, exist_ok=True)
    for fname, content in build_file_map(codeplug).items():
        path = os.path.join(directory, fname)
        with open(path, "w", newline="") as f:
            f.write(content)
        print(f"  Wrote {path}")


# ---------------------------------------------------------------------------
# WaveX (custom DM-32 firmware, https://wavexradio.com/dm32/). The WaveX CPS at
# wavexradio.com/dm32/cps saves the radio as a project file (Backups > Save project)
# and opens one again. The export puts this codeplug's zones, channels and talk group
# names into the user's own project, so their call sign, DMR ID, settings, Memories,
# repeater and satellite lists stay as the radio has them. The layout and limits are
# WaveX's own (wx-core.js: toProject, fromProject and LIM).
# ---------------------------------------------------------------------------

WAVEX_FORMAT = "wavex-dm32-channel-manager"
WAVEX_CHANNEL_NAME_LEN = 14   # WaveX's LIM.chName
WAVEX_ZONE_NAME_LEN = 16      # LIM.zoneName
WAVEX_TG_NAME_LEN = 12        # LIM.tgnName
WAVEX_TG_NAMES = 511          # LIM.tgnN
WAVEX_ZONES = 128             # LIM.zones
WAVEX_CHANNELS = 4000         # LIM.recs
WAVEX_MEMBERS = 4096          # LIM.members: zone places, all zones together
WAVEX_DMR_CONTACTS = 255      # CT.MAX
WAVEX_CONTACTS = (0xF78000 - 0x800000 - 4096) // 24   # LIM.idMax: 326,144 in the DMR ID database
WAVEX_PROJECT_MAX = 16 * 1024 * 1024  # bytes of project JSON accepted (a full one is about 2 MB)

WAVEX_PROJECT_FILE = "wavex_project.json"
WAVEX_ID_HEADERS = ["Radio ID", "Callsign", "First Name", "Last Name", "City", "State", "Country"]
WAVEX_POWER = {"Low": 1, "Mid": 2, "High": 3}  # 0 is the radio's default


class WaveXProjectError(ValueError):
    """The uploaded file is not a WaveX project this export can use; the message says why."""


def _wavex_ascii(text: str, limit: int) -> str:
    """As WaveX's ascii(): accents dropped, other characters outside ASCII as "?", then cut."""
    text = unicodedata.normalize("NFD", str(text or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.translate({0x2018: "'", 0x2019: "'", 0x201C: '"', 0x201D: '"', 0x2013: "-", 0x2014: "-"})
    return "".join(ch if " " <= ch <= "~" else "?" for ch in text)[:limit]


def _wavex_hz(mhz: float) -> int:
    return int(round(mhz * 1_000_000))


def _wavex_tone(tone: str) -> int:
    """
    The factory CPS's tone text as WaveX keeps it: 0 none, CTCSS in tenths of a hertz
    ("100.0" -> 1000), DCS 0x8000 | the octal code, 0x4000 inverted ("D023N" -> 0x8013).
    """
    tone = (tone or "").strip().upper().replace(" ", "")
    if tone in ("", "NONE", "OFF"):
        return 0
    if tone.startswith("D"):
        code, inverted = tone[1:].rstrip("NIR"), tone[-1:] in ("I", "R")
        if not code or any(c not in "01234567" for c in code):
            return 0
        return 0x8000 | int(code, 8) | (0x4000 if inverted else 0)
    try:
        hz = float(tone.removesuffix("HZ"))
    except ValueError:
        return 0
    return int(round(hz * 10)) if 50 <= hz <= 260 else 0


def _without_network(name: str) -> str:
    """'BM World' -> 'World': on WaveX a talk group's name goes with its number on every network."""
    first, _, rest = name.partition(" ")
    return rest if rest and first.isupper() and (len(first) <= 3 or first == "TGIF") else name


def check_wavex_project(project) -> dict:
    """The uploaded project, if it is one WaveX saved from a radio that was read; else WaveXProjectError."""
    if not isinstance(project, dict) or project.get("format") != WAVEX_FORMAT:
        raise WaveXProjectError("That file is not a WaveX project. In the WaveX CPS, read your radio, then "
                                "choose Backups > Save project, and choose the file it saves.")
    version = project.get("version")
    if not isinstance(version, int) or version > 1:
        raise WaveXProjectError("That project is from a newer WaveX CPS than this app knows. "
                                "Ask for an update of CodePlugger Modified.")
    ident = project.get("identity")
    if not isinstance(ident, dict) or not str(ident.get("call") or "").strip() or not ident.get("dmrId"):
        raise WaveXProjectError("That project has no call sign and DMR ID: it was saved before the radio was read. "
                                "In the WaveX CPS, read your radio first, then Save project again.")
    for key in ("zones", "records", "talkgroupNames"):
        if key in project and not isinstance(project[key], list):
            raise WaveXProjectError(f"That project's {key} is not a list: save it again from the WaveX CPS.")
    return project


def _wavex_tg_names(codeplug: Codeplug) -> list[tuple[int, str]]:
    """
    Talk group names (WaveX's "PC talk groups"): one name for each number, 12 characters,
    without the network prefix. The first channel's talk group wins a number two networks share.
    """
    seen, out = set(), []
    for c in codeplug.contacts:
        if c.call_type != "Group Call" or c.dmr_id in seen:
            continue
        seen.add(c.dmr_id)
        name = _wavex_ascii(_without_network(c.name), WAVEX_TG_NAME_LEN).rstrip()
        if name and name != str(c.dmr_id):  # a "name" that is only the number tells the radio nothing
            out.append((c.dmr_id, name))
    return out


def _wavex_record(ch: Channel, contacts: dict[str, Contact]) -> dict:
    """One channel as a WaveX project record (Hz, tones as numbers, power 1-3)."""
    rec = {"name": _wavex_ascii(ch.name, WAVEX_CHANNEL_NAME_LEN).rstrip(), "rx": _wavex_hz(ch.rx_freq),
           "tx": _wavex_hz(ch.tx_freq), "mode": 0, "wide": True, "rxTone": 0, "txTone": 0, "cc": 1, "ts": 1,
           "tg": 0, "group": True, "power": WAVEX_POWER.get(ch.power, 3), "sq": 0, "rxg": 0, "skip": False,
           "x": None}
    if ch.channel_type == "Digital":
        c = contacts.get(ch.tx_contact)
        rec.update(mode=1, wide=False, cc=ch.color_code if 0 <= ch.color_code <= 15 else 1,
                   ts=2 if ch.timeslot == 2 else 1, tg=c.dmr_id if c else 0,
                   group=not (c and c.call_type == "Private Call"))
    else:
        rec.update(rxTone=_wavex_tone(ch.ctcss_decode), txTone=_wavex_tone(ch.ctcss_encode), wide=not ch.narrow)
    if ch.wavex:
        rec.update(ch.wavex)
    if ch.rx_only:
        rec["tx"] = 0          # WaveX's receive-only channel: no transmit frequency
    return rec


# Hotspot channels in WaveX's other digital modes, one per reflector the user ticked (DVRef's lists). WaveX's own
# encodings (wx-core.js, chmode.c): modes 2 NXDN, 3 P25, 6 YSF, 7 M17, 8 D-STAR; on P25 and NXDN a reflector is
# reached by its talk group number; a YSF room, an M17 reflector and a D-STAR reflector are WaveX 1.7 channel
# settings, kept in rxTone, txTone and x.s35, with x.f28 bit 7 marking them set.
WAVEX_MODES = {"nxdn": (2, "NXDN"), "p25": (3, "P25"), "ysf": (6, "YSF"), "m17": (7, "M17"), "dstar": (8, "D-STAR")}
# D-STAR (wx-core.js dsRoute / dsRefl): x.s35[0] bits 0-4 the route (1-26: through a repeater's module A-Z), and the
# reflector as num | kind << 10 | module << 12 (kind 1 REF, 2 XRF, 3 DCS; module 1-26), its low 16 bits in
# x.s35[1:3], bit 16 in x.f28 bit 5. A hotspot is reached through module B, Pi-Star's and WPSD's default.
WAVEX_DSTAR_KINDS = {"REF": 1, "XRF": 2, "DCS": 3}
WAVEX_HOTSPOT_DSTAR_MODULE = "B"
_B40 = " ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-/."


def _b40(text: str, size: int = 7) -> int:
    """WaveX's b40Enc: an M17 name, first character in the lowest place; 0 if it won't fit."""
    text = text.upper().rstrip()
    if not text or len(text) > size or any(c not in _B40 for c in text):
        return 0
    v = 0
    for c in reversed(text):
        v = v * 40 + _B40.index(c)
    return v


def _number(text) -> int:
    try:
        return int(str(text).strip())
    except (TypeError, ValueError):
        return -1


def wavex_mode_record(kind: str, refl: dict, hz: int, tx_hz: int = 0) -> dict | None:
    """A hotspot channel for one reflector (listening on hz, sending on tx_hz: a duplex hotspot), or None if its
    number won't fit the mode."""
    mode, label = WAVEX_MODES[kind]
    number, name = _number(refl.get("designator")), str(refl.get("name") or "").strip()
    rec = {"rx": hz, "tx": tx_hz or hz, "mode": mode, "wide": False, "rxTone": 0, "txTone": 0, "cc": 1, "ts": 1, "tg": 0,
           "group": True, "power": WAVEX_POWER["Low"], "sq": 0, "rxg": 0, "skip": False, "x": None}
    if kind in ("p25", "nxdn"):
        if not 1 <= number <= 65535:
            return None
        # The mode first: NXDN and P25 reflectors share numbers and names (97 URF097), owner's request 2026-12-31
        rec.update(tg=number, name=f"{'NX' if kind == 'nxdn' else 'P25'} {number} {name}")
    elif kind == "ysf":
        if not 0 <= number <= 99999:
            return None
        rec.update(name=name or f"YSF {number}",
                   x={"f26": 0, "f28": 0x80, "s35": [number & 255, number >> 8 & 255, number >> 16 & 255, 0, 0]})
    elif kind == "dstar":  # "REF001C": reflector REF001, module C, linked through the hotspot's module B
        m = re.match(r"^(REF|XRF|DCS)(\d{3})([A-Z])$", str(refl.get("designator") or "").strip().upper())
        if not m or not 1 <= int(m.group(2)) <= 999:
            return None
        v = int(m.group(2)) | WAVEX_DSTAR_KINDS[m.group(1)] << 10 | (ord(m.group(3)) - 64) << 12
        route = ord(WAVEX_HOTSPOT_DSTAR_MODULE) - 64
        rec.update(name=f"{m.group(0)} {name}",
                   x={"f26": 0, "f28": 0x80 | (v >> 16 & 1) << 5, "s35": [route, v & 255, v >> 8 & 255, 0, 0]})
    else:  # m17: "M17-002" on its first module
        reflector = str(refl.get("designator") or "").strip().upper()
        reflector = reflector if reflector.startswith(("M17-", "URF")) else f"M17-{reflector}"
        v = _b40(reflector)
        if not v:
            return None
        modules = [m for m in refl.get("modules") or [] if isinstance(m, str) and len(m) == 1 and m.isalpha()]
        module = (modules[0] if modules else "A").upper()
        high = v // 65536
        rec.update(name=f"{reflector} {module} {name}", txTone=v % 65536,
                   x={"f26": 0, "f28": 0x80, "s35": [high & 255, high >> 8 & 255, high >> 16 & 255, ord(module), 0]})
    rec["name"] = _wavex_ascii(rec["name"], WAVEX_CHANNEL_NAME_LEN).rstrip()
    return rec


# RepeaterBook's other digital repeaters (P25, NXDN, YSF, D-STAR, M17) as WaveX channels. Each mode's own settings are
# kept as WaveX 1.7 keeps them (wx-core.js chm: bytes 22-25 are rxTone/txTone, 35-39 x.s35, x.f28 0x80 marks them).
WAVEX_REPEATER_MODES = {"P25": (3, "P25"), "NXDN": (2, "NXDN"), "YSF": (6, "YSF"), "DSTAR": (8, "D-STAR"),
                        "M17": (7, "M17")}
WAVEX_REPEATER_TG = {"P25": 1, "NXDN": 1}   # talk group 1, the usual one on a conventional P25 or NXDN repeater


def _state_abbrev_of(state: str) -> str:
    from .builder import _STATE_ABBREV    # (builder doesn't import this module)
    return _STATE_ABBREV.get(state, state[:2].upper() or "XX")


def _small(text, low: int, high: int) -> int | None:
    n = _number(text) if str(text or "").strip().isdigit() else None
    return n if n is not None and low <= n <= high else None


def _nac(text) -> int | None:
    """A P25 NAC: hex 000-FFF ("293", "$293", "0x293")."""
    t = str(text or "").strip().lower().removeprefix("$").removeprefix("0x")
    if not t or len(t) > 3 or any(c not in "0123456789abcdef" for c in t):
        return None
    return int(t, 16)


def _dstar_module(mhz: float) -> int:
    """The usual D-STAR module for a band: A 23 cm, B 70 cm, C 2 m (1-26 for A-Z)."""
    return 3 if mhz < 200 else 2 if mhz < 1000 else 1


def wavex_repeater_record(row: dict, name: str, power: str = "High") -> tuple[dict | None, str]:
    """A WaveX channel for one RepeaterBook repeater of another digital mode, and a note ("" when all is known)."""
    mode, label = WAVEX_REPEATER_MODES[row["mode"]]
    s, note = row.get("settings") or {}, ""
    rec = {"name": _wavex_ascii(name, WAVEX_CHANNEL_NAME_LEN).rstrip(), "rx": _wavex_hz(row["rx_freq"]),
           "tx": _wavex_hz(row["tx_freq"]), "mode": mode, "wide": False, "rxTone": 0, "txTone": 0, "cc": 1, "ts": 1,
           "tg": int(s["tg"]) if str(s.get("tg") or "").isdigit() and 1 <= int(s["tg"]) <= 65519
           else WAVEX_REPEATER_TG.get(row["mode"], 0), "group": True, "power": WAVEX_POWER.get({"Middle": "Mid"}.get(power, power), 3), "sq": 0,
           "rxg": 0, "skip": False, "x": None}
    marked = lambda s35=None: {"f26": 0, "f28": 0x80, "s35": list(s35 or [0, 0, 0, 0, 0])}
    if row["mode"] == "P25":
        nac = _nac(s.get("nac"))
        if nac is None:
            note = "no NAC listed: the radio's own is used"
        else:
            rec.update(rxTone=0x8000 | nac, txTone=0x8000 | nac, x=marked())
    elif row["mode"] == "NXDN":
        ran = _small(s.get("ran"), 0, 63)
        if ran is None:
            note = "no RAN listed: the radio's own is used"
        else:
            rec.update(rxTone=(ran + 1) | (ran + 1) << 8, x=marked())
    elif row["mode"] == "YSF":
        up, down = _small(s.get("dgid_up"), 0, 99), _small(s.get("dgid_down"), 0, 99)
        if up is not None:
            rec["tg"] = 100 if up == 0 else up          # the TX DG-ID, in the talk group field (1.6's place)
        if down:
            rec.update(rxTone=down, x=marked())          # the RX DG-ID; 0 listens to every DG-ID
        if up is None and down is None:
            note = "no DG-ID listed: the radio sends its own"
    elif row["mode"] == "DSTAR":
        call = str(row.get("callsign") or "").strip().upper()
        v = _b40(call)
        if not v:
            return None, "its callsign doesn't fit a D-STAR repeater call"
        listed = str(s.get("module") or "").strip().upper()[:1]
        if listed.isascii() and listed.isalpha():   # RadioID lists the module
            module, note = ord(listed) - 64, ""
        else:
            module = _dstar_module(row["rx_freq"])
            note = f"through {call} module {chr(64 + module)} (the band's usual one): check it with the repeater's listing"
        rec.update(rxTone=v % 65536, txTone=v // 65536 % 65536,
                   x=marked([module, 0, 0, 0, v // 4294967296 & 255]))
    else:  # M17
        can = _small(s.get("can"), 0, 15)
        if can is None:
            note = "no CAN listed: the radio's own is used"
        else:
            rec.update(rxTone=can + 1, x=marked())
    return rec, note


def wavex_problems(codeplug: Codeplug) -> list[str]:
    """What the radio could not hold, in words for the README (empty when everything fits)."""
    out = []
    zoned = {n for z in codeplug.zones for n in z.channels}
    zones = len(codeplug.zones) + any(ch.name not in zoned for ch in codeplug.channels)
    if zones > WAVEX_ZONES:
        out.append(f"{zones} zones: WaveX holds {WAVEX_ZONES}; the last ones are left out.")
    if len(codeplug.channels) > WAVEX_CHANNELS:
        out.append(f"{len(codeplug.channels)} channels: WaveX holds {WAVEX_CHANNELS}; the last ones are left out.")
    places = sum(len(z.channels) for z in codeplug.zones) + len({ch.name for ch in codeplug.channels} - zoned)
    if places > WAVEX_MEMBERS:
        out.append(f"{places} places in zones: WaveX holds {WAVEX_MEMBERS} in all; the last ones are left out.")
    groups = {c.dmr_id for c in codeplug.contacts if c.call_type == "Group Call"}
    if len(groups) > WAVEX_TG_NAMES:
        out.append(f"{len(groups)} talk groups: WaveX keeps names for {WAVEX_TG_NAMES}; the rest show as numbers.")
    return out


# Zones this app makes itself: hotspot modes, other digital repeaters by state, loose channels
_APP_ZONE = re.compile(r"^(HS .+|[A-Z]{2} (P25|NXDN|YSF|D-STAR|M17)\d*|Other)$")


def kept_zone_warnings(zones: list[dict], records: list[dict], names: set[str]) -> list[str]:
    """WaveX's own warnings (wx-core.js check) for the zones the user made: a DMR channel without a talk group,
    a name used twice, the same channel twice in a zone; and names WaveX cuts to 14 when it reads the file."""
    out, seen_names = [], {}
    for i, r in enumerate(records):
        seen_names.setdefault(str(r.get("name") or ""), []).append(i)
    for z in zones:
        if z["name"] not in names:
            continue
        same = {}
        for pos, m in enumerate(z["members"], 1):
            r = records[m]
            label = f"{z['name']}, channel {pos} ({r.get('name') or 'no name'})"
            if len(str(r.get("name") or "")) > WAVEX_CHANNEL_NAME_LEN:
                out.append(f"{label}: the name is longer than {WAVEX_CHANNEL_NAME_LEN} characters; WaveX cuts it.")
            if r.get("mode") == 1 and not r.get("tg"):
                out.append(f"{label}: DMR without a talk group, the radio calls 9.")
            first = seen_names.get(str(r.get("name") or ""), [m])[0]
            if first != m:   # as WaveX says it: on the later one
                where = next((p for p, x in enumerate(z["members"], 1) if x == first), None)
                out.append(f"{label}: the name is also used by " + (f"channel {where} in this zone." if where
                                                                    else "a channel in another zone."))
            key = (r.get("mode"), r.get("rx"), r.get("tx"), r.get("rxTone"), r.get("txTone"), r.get("tg"), r.get("cc"), r.get("ts"))
            if key in same:
                out.append(f"{label}: the same as channel {same[key]} in this zone.")
            else:
                same[key] = pos
    return out


def build_wavex_project(codeplug: Codeplug, project: dict, add_dmr_contacts: bool = False,
                        saved: str = "", reflectors: dict | None = None,
                        hotspot_mhz: float = 0.0, hotspot_tx_mhz: float = 0.0, nxdn_id: int = 0,
                        digital: list[dict] | None = None, power: str = "High",
                        made_before: set[str] | None = None, kept: dict | None = None) -> tuple[dict, list[str]]:
    """
    The user's project with this codeplug's zones, channels and talk group names in place
    of the ones it had. Everything else (identity, settings, Memories, receive lists,
    repeaters, satellites, the picture ...) is kept as it was saved. With add_dmr_contacts,
    the codeplug's talk groups join the radio's DMR contacts. Returns the project and notes.
    With made_before (the zone names this app made for the user before), the project's other zones, ones the
    user made in the WaveX CPS, are kept after this codeplug's, with their channels; `kept` gets their names and
    WaveX's warnings about them (kept_zone_warnings).
    """
    project, notes = dict(check_wavex_project(project)), []
    contacts = {c.name: c for c in codeplug.contacts}
    by_name = {ch.name: ch for ch in codeplug.channels}
    zoned = {n for z in codeplug.zones for n in z.channels}
    zones = [(z.name, z.channels) for z in codeplug.zones]
    loose = [ch.name for ch in codeplug.channels if ch.name not in zoned]
    if loose:
        zones.append(("Other", loose))

    records, index, out_zones, places = [], {}, [], 0
    for zone_name, names in zones[:WAVEX_ZONES]:
        members = []
        for name in names:
            ch = by_name.get(name)
            if ch is None or places >= WAVEX_MEMBERS:
                continue
            if name not in index:
                if len(records) >= WAVEX_CHANNELS:
                    continue
                index[name] = len(records)
                records.append(_wavex_record(ch, contacts))
            members.append(index[name])
            places += 1
        out_zones.append({"name": _wavex_ascii(zone_name, WAVEX_ZONE_NAME_LEN).rstrip(), "members": members, "x": None})

    # A hotspot zone for each other mode with reflectors ticked
    mode_names = []
    for kind, (_, label) in WAVEX_MODES.items():
        chosen = (reflectors or {}).get(kind) or []
        if not chosen or not hotspot_mhz:
            continue
        if len(out_zones) >= WAVEX_ZONES:
            notes.append(f"The HS {label} zone was left out: WaveX holds {WAVEX_ZONES} zones.")
            continue
        members, skipped = [], 0
        for refl in chosen:
            rec = wavex_mode_record(kind, refl, _wavex_hz(hotspot_mhz),
                                    _wavex_hz(hotspot_tx_mhz) if hotspot_tx_mhz else 0)
            if rec is None or len(records) >= WAVEX_CHANNELS or places >= WAVEX_MEMBERS:
                skipped += 1
                continue
            members.append(len(records))
            records.append(rec)
            places += 1
            number = _number(refl.get("designator"))
            if kind != "m17" and number > 0 and refl.get("name"):
                mode_names.append({"type": label, "number": number,
                                   "name": _wavex_ascii(str(refl["name"]), WAVEX_TG_NAME_LEN).rstrip()})
        if members:
            out_zones.append({"name": f"HS {label}", "members": members, "x": None})
            where = (f"{hotspot_mhz:.4f} MHz (transmitting on {hotspot_tx_mhz:.4f})"
                     if hotspot_tx_mhz and hotspot_tx_mhz != hotspot_mhz else f"{hotspot_mhz:.4f} MHz")
            notes.append(f"HS {label}: {len(members)} hotspot channels on {where}"
                         + (" (WaveX 1.7 or newer: the room is a channel setting)" if kind == "ysf" else "")
                         + (" (WaveX 1.7 or newer: the reflector is a channel setting)" if kind == "m17" else "")
                         + (f" (WaveX 1.7 or newer: each links its reflector through the hotspot's module "
                            f"{WAVEX_HOTSPOT_DSTAR_MODULE}; set D-Star RPT1 module {WAVEX_HOTSPOT_DSTAR_MODULE} in "
                            f"WPSD or Pi-Star, and turn D-Star on)" if kind == "dstar" else "")
                         + (f"; {skipped} left out" if skipped else "") + ".")
    # RepeaterBook's other digital repeaters ticked in step 5: a zone for each state and mode, 64 a zone
    by_zone: dict[tuple[str, str], list[dict]] = {}
    for row in digital or []:
        if row.get("mode") in WAVEX_REPEATER_MODES:
            by_zone.setdefault((_state_abbrev_of(row.get("state", "")), row["mode"]), []).append(row)
    unsure: list[str] = []
    for (st, mode), rows in sorted(by_zone.items()):
        label = WAVEX_REPEATER_MODES[mode][1]
        for page, start in enumerate(range(0, len(rows), 64)):
            zone_name = f"{st} {label}" + (str(page + 1) if page else "")
            if len(out_zones) >= WAVEX_ZONES:
                notes.append(f"The {zone_name} zone was left out: WaveX holds {WAVEX_ZONES} zones.")
                continue
            members = []
            for row in rows[start:start + 64]:
                if len(records) >= WAVEX_CHANNELS or places >= WAVEX_MEMBERS:
                    break
                town = str(row.get("city") or "").strip()
                # one repeater site often has several (a 2 m and a 70 cm module): the frequency tells them apart
                name = (str(row.get("name") or "").strip()   # the name you gave one of your own
                        or callsign_name(row["callsign"], town, row["rx_freq"], WAVEX_CHANNEL_NAME_LEN))
                rec, why = wavex_repeater_record(row, name, power)
                if rec is None:
                    unsure.append(f"{row['callsign']} ({label}) left out: {why}")
                    continue
                if why:
                    unsure.append(f"{row['callsign']} ({label}): {why}")
                members.append(len(records))
                records.append(rec)
                places += 1
            if members:
                out_zones.append({"name": _wavex_ascii(zone_name, WAVEX_ZONE_NAME_LEN).rstrip(), "members": members, "x": None})
                notes.append(f"{zone_name}: {len(members)} RepeaterBook repeaters (WaveX 1.7 or newer keeps their "
                             f"{ {'P25': 'NAC', 'NXDN': 'RAN', 'YSF': 'DG-IDs', 'DSTAR': 'repeater call', 'M17': 'CAN'}[mode]}).")
    notes.extend(unsure[:40] + ([f"... and {len(unsure) - 40} more like these."] if len(unsure) > 40 else []))
    if made_before is not None:   # zones the user made in the WaveX CPS: kept, after this codeplug's
        yours, left = [], []
        made = {_wavex_ascii(n, WAVEX_ZONE_NAME_LEN).rstrip() for n in made_before} | {z["name"] for z in out_zones}
        old_records, moved = project.get("records") or [], {}
        # A kept channel set exactly like one this codeplug makes (the name aside) uses the codeplug's own, with its
        # current name: a copy would repeat the name in another zone (WaveX warns) and keep an old name.
        def same(r: dict) -> str:
            return json.dumps({k: v for k, v in r.items() if k != "name"}, sort_keys=True, default=str)
        made_here: dict[str, int] = {}
        for i, r in enumerate(records):
            made_here.setdefault(same(r), i)
        reused = 0
        for z in project.get("zones") or []:
            name = str(z.get("name") or "") if isinstance(z, dict) else ""
            if not name or name in made or _APP_ZONE.match(name):
                continue
            if len(out_zones) >= WAVEX_ZONES:
                left.append(name)
                continue
            members = []
            for m in z.get("members") or []:
                if not isinstance(m, int) or not 0 <= m < len(old_records) or not isinstance(old_records[m], dict):
                    continue
                if m not in moved:
                    if (i := made_here.get(same(old_records[m]))) is not None:
                        moved[m] = i
                        reused += 1
                    elif len(records) >= WAVEX_CHANNELS:
                        continue
                    else:
                        moved[m] = len(records)
                        records.append(dict(old_records[m]))
                if moved[m] in members and moved[m] in made_here.values():   # two kept channels became this
                    continue                                                  # codeplug's one: listed once
                if places >= WAVEX_MEMBERS:
                    break
                members.append(moved[m])
                places += 1
            out_zones.append({"name": name, "members": members, "x": z.get("x")})
            yours.append(name)
        if yours:
            notes.append(f"Kept from your WaveX project: {', '.join(yours)} (zones you made yourself, with their "
                         f"channels, after this codeplug's)."
                         + (f" {reused} of their channels are set like this codeplug's own, so they use those, with "
                            f"this codeplug's names." if reused else ""))
        if left:
            notes.append(f"Left out of your own zones: {', '.join(left)}. WaveX holds {WAVEX_ZONES} zones.")
        if kept is not None:
            kept["zones"] = yours
            kept["warnings"] = kept_zone_warnings(out_zones, records, set(yours))
            notes.extend(kept["warnings"][:20])
    project.update(zones=out_zones, records=records)

    # Your NXDN ID from step 1, only where the radio has none: an ID set on the radio stays
    ident = project.get("identity")
    if isinstance(ident, dict) and 1 <= int(nxdn_id or 0) <= 65519:
        if not ident.get("nxdnId"):
            project["identity"] = {**ident, "nxdnId": int(nxdn_id)}
            notes.append(f"NXDN ID {int(nxdn_id)} set: the project had none.")
        elif int(ident["nxdnId"]) != int(nxdn_id):
            notes.append(f"The radio's NXDN ID {ident['nxdnId']} is kept (step 1 has {int(nxdn_id)}).")

    # Talk group names: this codeplug's, then the project's own for other numbers, 511 in all
    names = [{"type": "DMR", "number": n, "name": name} for n, name in _wavex_tg_names(codeplug)] + mode_names
    ours = {("DMR", n) for n, _ in _wavex_tg_names(codeplug)} | {(t["type"], t["number"]) for t in mode_names}
    for t in codeplug.tg_names:   # a trunked system's talkgroups: after this codeplug's own, each number once
        if (t["type"], t["number"]) not in ours:
            ours.add((t["type"], t["number"]))
            names.append({"type": t["type"], "number": t["number"],
                          "name": _wavex_ascii(t["name"], WAVEX_TG_NAME_LEN).strip() or str(t["number"])})
    kept = [t for t in project.get("talkgroupNames") or []
            if isinstance(t, dict) and (str(t.get("type", "DMR")).upper(), t.get("number")) not in ours]
    project["talkgroupNames"] = (names + kept)[:WAVEX_TG_NAMES]
    if len(names) + len(kept) > WAVEX_TG_NAMES:
        notes.append(f"{len(names) + len(kept) - WAVEX_TG_NAMES} talk group names left out: "
                     f"WaveX keeps {WAVEX_TG_NAMES}.")

    if add_dmr_contacts:
        have = project.get("dmrContacts")
        if not isinstance(have, list):
            notes.append("No DMR contacts were added: the project has none read from the radio. In the WaveX CPS, "
                         "tick DMR contacts when you read the radio, save the project again and upload that.")
        else:
            out = [c for c in have if isinstance(c, dict)]
            ids = {c.get("id") for c in out}
            added = left = 0
            for c in codeplug.contacts:
                if c.call_type != "Group Call" or c.dmr_id in ids:
                    continue
                if len(out) >= WAVEX_DMR_CONTACTS:
                    left += 1
                    continue
                name = _wavex_ascii(_without_network(c.name), WAVEX_TG_NAME_LEN).rstrip() or str(c.dmr_id)
                out.append({"name": name, "id": c.dmr_id, "call": "Group"})
                ids.add(c.dmr_id)
                added += 1
            project["dmrContacts"] = out
            notes.append(f"{added} talk groups added to the radio's DMR contacts ({len(out)} now)"
                         + (f"; {left} left out: the radio keeps {WAVEX_DMR_CONTACTS}." if left else "."))
    if saved:
        project["saved"] = saved
    return project, notes


def write_wavex_ids_csv(codeplug: Codeplug) -> str:
    """The address book as a RadioID user list, which WaveX loads into its DMR ID database."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(WAVEX_ID_HEADERS)
    for p in codeplug.address_book:
        first, _, last = str(p.get("name") or "").strip().partition(" ")
        w.writerow([p["radio_id"], str(p.get("callsign") or "").upper(), first, last.strip(),
                    *(str(p.get(k) or "") for k in ("city", "state", "country"))])
    return buf.getvalue()


def write_wavex_readme(codeplug: Codeplug, project: dict, notes: list[str] = (), generated: str = "") -> str:
    ident = project.get("identity") or {}
    call, dmr_id = str(ident.get("call") or ""), ident.get("dmrId")
    files = [f"{WAVEX_PROJECT_FILE:<24} your WaveX project with this codeplug's zones, channels"
             f"\n{'':<27}and talk group names"]
    if codeplug.address_book:
        files.append(f"wavex_dmr_ids.csv        {len(codeplug.address_book):,} people by DMR ID (the DMR ID database)"
                     + _left_out(codeplug, WAVEX_CONTACTS).replace("\n  ", "\n                           "))
    # Counted from the project written, which also holds the hotspot channels of other modes
    records, zones = project.get("records") or [], project.get("zones") or []
    by_mode = [("DMR", 1), ("FM", 0)] + [(label, mode) for mode, label in WAVEX_MODES.values()]
    kinds = ", ".join(f"{n} {label}" for label, mode in by_mode
                      if (n := sum(r.get("mode") == mode for r in records)) or label in ("DMR", "FM"))
    lines = [
        "CodePlugger Modified — WaveX Codeplug Import Instructions",
        *([f"Generated {generated}"] if generated else []),
        "=" * 57,
        "",
        f"For a Baofeng DM-32 running WaveX 1.4.1 or newer. {len(zones)} zones, "
        f"{len(records)} channels ({kinds}).",
        "",
        "FILES",
        "-----",
        *("  " + f for f in files),
        "",
        "IMPORT",
        "------",
        "1. On the radio: Settings > Scan & more > Cable = PC link. Plug in the",
        "   programming cable and close Baofeng's CPS and CHIRP.",
        "2. In Chrome or Edge, open https://wavexradio.com/dm32/cps and connect.",
        f"3. Backups > Open file: choose {WAVEX_PROJECT_FILE}. Look through the zones",
        "   and channels, then Write to radio: it writes only what differs.",
    ]
    if codeplug.address_book:
        lines += ["4. Import wavex_dmr_ids.csv for the DMR ID database, then write again."]
    lines += [
        "",
        "WHAT IS KEPT",
        "------------",
        f"Your call sign and DMR ID ({call}, {dmr_id}), settings, Memories, receive",
        "lists, repeater and satellite lists and boot picture are the ones in the",
        "project you uploaded" + (f", saved by WaveX {project.get('radioFirmware')}." if project.get("radioFirmware")
                                  else "."),
        "The zones, channels and talk group names are this codeplug's: the ones the",
        "project had are replaced. Talk group names for other numbers are kept.",
        "",
        "NOTES",
        "-----",
        f"- Channel names are at most {WAVEX_CHANNEL_NAME_LEN} characters and talk group names "
        f"{WAVEX_TG_NAME_LEN}, as WaveX keeps them.",
        "- Talk group names leave out the network (BM, NE ...): on WaveX a name",
        "  goes with the number on every network. The zone names keep it.",
        "- The zones Baofeng's firmware left on the radio stay as WaveX's read-only",
        "  \"old\" zones; Settings can hide them.",
    ]
    if codeplug.radio_id and dmr_id and int(codeplug.radio_id) != int(dmr_id):
        lines.append(f"- This codeplug was made for DMR ID {codeplug.radio_id}, but the project's radio has "
                     f"{dmr_id}: the radio keeps {dmr_id}.")
    lines += ["- " + p for p in wavex_problems(codeplug)]
    lines += ["- " + n for n in [*codeplug.notes, *notes]]
    return "\n".join(lines) + "\n" + codeplug.details_section()


def write_wavex_zip(codeplug: Codeplug, project: dict, add_dmr_contacts: bool = False,
                    generated: str = "", reflectors: dict | None = None, hotspot_mhz: float = 0.0,
                    hotspot_tx_mhz: float = 0.0, nxdn_id: int = 0, digital: list[dict] | None = None,
                    power: str = "High", made_before: set[str] | None = None, kept: dict | None = None) -> bytes:
    """The user's WaveX project with this codeplug in it, the DMR ID list and a README, with the factory credits."""
    out, notes = build_wavex_project(codeplug, project, add_dmr_contacts, generated[:10], reflectors, hotspot_mhz,
                                     hotspot_tx_mhz, nxdn_id, digital, power, made_before, kept)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        readme = write_wavex_readme(codeplug, out, notes, generated)
        readme = _with_credits(readme)
        zf.writestr("README.txt", readme)
        zf.writestr(WAVEX_PROJECT_FILE, json.dumps(out, indent=1, ensure_ascii=False))
        if codeplug.address_book:
            zf.writestr("wavex_dmr_ids.csv", write_wavex_ids_csv(codeplug))
    return buf.getvalue()
