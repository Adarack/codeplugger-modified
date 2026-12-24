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
import zipfile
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
        0,                              # Forbid TX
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
        "25KHz",
        "None",
        "Allow TX",
        "None",
        3,                              # Squelch
        "Off",                          # APRS Report Type
        0,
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


REPEATERBOOK_CREDIT = """


CREDITS
-------
Analog repeaters: Data courtesy of RepeaterBook.com.
https://www.repeaterbook.com/
"""


def _left_out(codeplug: Codeplug, limit: int) -> str:
    """A README line when more people were chosen than the radio holds."""
    if not codeplug.address_book_left_out:
        return ""
    return (f"\n  {codeplug.address_book_left_out:,} more people were chosen, but the radio holds {limit:,}: the ones"
            f"\n  kept are those in your states first, then your country, then your continent.")


def write_readme(codeplug: Codeplug) -> str:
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


NEDECN_CREDIT = """
NEDECN repeaters and talkgroups: from the New England Digital Emergency
Communications Network's repeater list and repeater pages.
https://nedecn.org/
"""


def write_zip(codeplug: Codeplug, credit_repeaterbook: bool = False, generated: str = "",
              credit_nedecn: bool = False) -> bytes:
    """Return a ZIP archive containing the CSV files plus a README, dated when generated is given."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        readme = write_readme(codeplug)
        if generated:
            first, _, rest = readme.partition("\n")
            readme = f"{first}\nGenerated {generated}\n{rest}"
        if credit_repeaterbook:
            readme = readme.rstrip("\n") + REPEATERBOOK_CREDIT
        if credit_nedecn:
            if "\nCREDITS\n" not in readme:
                readme = readme.rstrip("\n") + "\n\n\nCREDITS\n-------"
            readme = readme.rstrip("\n") + "\n" + NEDECN_CREDIT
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
# WaveX (custom DM-32 firmware, https://wavexradio.com/dm32/). Its CPS at
# wavexradio.com/dm32/cps imports these files: the layouts are the ones WaveX writes
# itself (wx-core.js, exportWaveX and the readers it detects files by).
# ---------------------------------------------------------------------------

WAVEX_CHANNEL_NAME_LEN = 14   # WaveX's LIM.chName
WAVEX_ZONE_NAME_LEN = 16      # LIM.zoneName
WAVEX_TG_NAME_LEN = 12        # LIM.tgnName
WAVEX_TG_NAMES = 511          # LIM.tgnN
WAVEX_ZONES = 128             # LIM.zones
WAVEX_CHANNELS = 4000         # LIM.recs
WAVEX_CONTACTS = (0xF78000 - 0x800000 - 4096) // 24   # LIM.idMax: 326,144 in the DMR ID database

WAVEX_CHANNEL_HEADERS = ["Zone", "Name", "RX MHz", "TX MHz", "Mode", "Wide", "RX tone", "TX tone",
                         "TG / ID", "Call", "CC", "TS", "RX list", "SQ", "Power", "Scan skip"]
WAVEX_TG_NAME_HEADERS = ["Type", "Decimal", "Alpha Tag"]
WAVEX_ID_HEADERS = ["Radio ID", "Callsign", "First Name", "Last Name", "City", "State", "Country"]


def _wavex_freq(mhz: float) -> str:
    """As WaveX writes them: four decimals at least, six at most ("146.5200", "449.93750")."""
    text = f"{mhz:.6f}"
    while text[-1] == "0" and len(text.split(".")[1]) > 4:
        text = text[:-1]
    return text


def _wavex_tone(tone: str) -> str:
    """The factory CPS's "None" / "100.0" / "D023N" as WaveX writes them: "" / "100.0" / "D023N"."""
    tone = (tone or "").strip()
    return "" if tone.casefold() in ("", "none", "off") else tone


def _without_network(name: str) -> str:
    """'BM World' -> 'World': on WaveX a talk group's name goes with its number on every network."""
    first, _, rest = name.partition(" ")
    return rest if rest and first.isupper() and len(first) <= 3 else name


def write_wavex_channels_csv(codeplug: Codeplug) -> str:
    """Every zone's channels, one row each, in the WaveX CSV layout (Zone first)."""
    contacts = {c.name: c for c in codeplug.contacts}
    channels = {ch.name: ch for ch in codeplug.channels}
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(WAVEX_CHANNEL_HEADERS)
    placed = set()
    rows = [(z.name, name) for z in codeplug.zones for name in z.channels]
    rows += [("", ch.name) for ch in codeplug.channels if not any(ch.name in z.channels for z in codeplug.zones)]
    for zone, name in rows:
        ch = channels.get(name)
        if ch is None:
            continue
        placed.add(name)
        tx = "" if round(ch.tx_freq, 6) == round(ch.rx_freq, 6) else _wavex_freq(ch.tx_freq)
        power = ch.power if ch.power in ("Low", "Mid", "High") else "High"
        if ch.channel_type == "Digital":
            c = contacts.get(ch.tx_contact)
            tg, call = (c.dmr_id, "Private" if c.call_type == "Private Call" else "Group") if c else ("", "Group")
            row = [zone, ch.name, _wavex_freq(ch.rx_freq), tx, "DMR", "N", "", "", tg, call,
                   ch.color_code, ch.timeslot, 0, "", power, ""]
        else:
            row = [zone, ch.name, _wavex_freq(ch.rx_freq), tx, "FM", "W", _wavex_tone(ch.ctcss_decode),
                   _wavex_tone(ch.ctcss_encode), "", "", "", "", "", "", power, ""]
        w.writerow(row)
    return buf.getvalue()


def write_wavex_tg_names_csv(codeplug: Codeplug) -> str:
    """
    Talk group names (WaveX's "PC talk groups"): one name for each number, 12 characters,
    without the network prefix. The first channel's talk group wins a number two networks share.
    """
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(WAVEX_TG_NAME_HEADERS)
    seen, written = set(), 0
    for c in codeplug.contacts:
        if c.call_type != "Group Call" or c.dmr_id in seen or written >= WAVEX_TG_NAMES:
            continue
        seen.add(c.dmr_id)
        name = _without_network(c.name)[:WAVEX_TG_NAME_LEN].rstrip()
        if name != str(c.dmr_id):  # a "name" that is only the number tells the radio nothing
            w.writerow(["DMR", c.dmr_id, name])
            written += 1
    return buf.getvalue()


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


def wavex_problems(codeplug: Codeplug) -> list[str]:
    """What the radio could not hold, in words for the README (empty when everything fits)."""
    out = []
    if len(codeplug.zones) > WAVEX_ZONES:
        out.append(f"{len(codeplug.zones)} zones: WaveX holds {WAVEX_ZONES}.")
    if len(codeplug.channels) > WAVEX_CHANNELS:
        out.append(f"{len(codeplug.channels)} channels: WaveX holds {WAVEX_CHANNELS}.")
    groups = {c.dmr_id for c in codeplug.contacts if c.call_type == "Group Call"}
    if len(groups) > WAVEX_TG_NAMES:
        out.append(f"{len(groups)} talk groups: WaveX keeps names for {WAVEX_TG_NAMES}; the rest show as numbers.")
    return out


def write_wavex_readme(codeplug: Codeplug, generated: str = "") -> str:
    files = ["wavex_channels.csv       zones and channels"]
    if any(c.call_type == "Group Call" for c in codeplug.contacts):
        files.append("wavex_talk_groups.csv    talk group names")
    if codeplug.address_book:
        files.append(f"wavex_dmr_ids.csv        {len(codeplug.address_book):,} people by DMR ID (the DMR ID database)"
                     + _left_out(codeplug, WAVEX_CONTACTS).replace("\n  ", "\n                           "))
    digital = sum(ch.channel_type == "Digital" for ch in codeplug.channels)
    lines = [
        "CodePlugger Modified — WaveX Codeplug Import Instructions",
        *([f"Generated {generated}"] if generated else []),
        "=" * 57,
        "",
        f"For a Baofeng DM-32 running WaveX 1.4.1 or newer. {len(codeplug.zones)} zones, "
        f"{len(codeplug.channels)} channels ({digital} DMR, {len(codeplug.channels) - digital} FM).",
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
        "3. Read the radio first, so the CPS starts from what it holds.",
        "4. Import all the files above together (choose them at once), check the",
        "   preview, then write to the radio.",
        f"5. Your DMR ID is not in these files: set {codeplug.radio_id or 'it'}"
        f"{' (' + codeplug.radio_name + ')' if codeplug.radio_name else ''} in the CPS",
        "   (Contacts and IDs) if the radio does not have it yet. Channels use the",
        "   radio's own ID.",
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
    lines += ["- " + p for p in wavex_problems(codeplug)]
    return "\n".join(lines) + "\n"


def build_wavex_file_map(codeplug: Codeplug) -> dict[str, str]:
    files = {"wavex_channels.csv": write_wavex_channels_csv(codeplug)}
    if any(c.call_type == "Group Call" for c in codeplug.contacts):
        files["wavex_talk_groups.csv"] = write_wavex_tg_names_csv(codeplug)
    if codeplug.address_book:
        files["wavex_dmr_ids.csv"] = write_wavex_ids_csv(codeplug)
    return files


def write_wavex_zip(codeplug: Codeplug, credit_repeaterbook: bool = False, generated: str = "",
                    credit_nedecn: bool = False) -> bytes:
    """The WaveX files and their README, with the same credits as the factory export."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        readme = write_wavex_readme(codeplug, generated)
        if credit_repeaterbook:
            readme = readme.rstrip("\n") + REPEATERBOOK_CREDIT
        if credit_nedecn:
            if "\nCREDITS\n" not in readme:
                readme = readme.rstrip("\n") + "\n\n\nCREDITS\n-------"
            readme = readme.rstrip("\n") + "\n" + NEDECN_CREDIT
        zf.writestr("README.txt", readme)
        for fname, content in build_wavex_file_map(codeplug).items():
            zf.writestr(fname, content)
    return buf.getvalue()
