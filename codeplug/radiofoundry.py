"""
A codeplug for RadioFoundry, the open firmware (https://radiofoundry.org), as a qdmr YAML file: the "extensible
codeplug" its Codeplug Editor opens (Open File) and writes to the radio. RadioFoundry's spec of the file:
https://radiofoundry.org/docs/spec/qdmr-yaml.html

The file holds the channels, zones, contacts (talk groups) and RX group lists, and the radio's DMR ID and name.
Opening it in the editor replaces those tables; the radio's other settings and its DMR ID database stay.

RadioFoundry plays a group call only for the channel's own talk group, its RX group list, an all call or a reply,
unless Monitor is held or "hear all" is latched (core/dmr/call/dmr_call.c group_listened). So each repeater's
channels get one list with all of that repeater's talk groups, and each hotspot zone one with its own: on any of them
the radio hears every talk group the repeater carries on that time slot. Repeaters with the same talk groups share a
list. (WaveX plays every group when a channel has no list, and Baofeng's firmware with GroupCall Match off ignores
them, so the other exports don't need lists.)

Other digital modes go in the editor's own `radioFoundry` block, which qdmr reads past
(qdmr-yaml.md 3.7): a P25 or NXDN hotspot channel is a DMR channel element with a block naming its mode. On P25 and
NXDN a reflector is reached by its talk group, the channel's contact. RadioFoundry's DM-32UV build has P25 and NXDN
(feature-matrix.md); YSF channels can't choose a room and M17 isn't built, so those reflectors aren't used.
"""
from __future__ import annotations

import io
import json
import re
import zipfile

from .models import Channel, Codeplug, Contact

QDMR_VERSION = "0.15.1"
NAME_LEN = 16                 # channel, zone, contact and list names
RADIO_NAME_LEN = 8            # the radio name (callsign)
CHANNELS = 1024
ZONES = 68
ZONE_CHANNELS = 80
CONTACTS = 1024
GROUP_LISTS = 76
GROUP_LIST_CONTACTS = 32
YAML_FILE = "codeplug.yaml"
POWER = {"High": "High", "Middle": "Mid", "Mid": "Mid", "Low": "Low"}

# The modes a hotspot zone can be made for, with the settings a hotspot (MMDVM, as WPSD runs it) uses:
# P25 on NAC 293, receiving any NAC; NXDN at 4800 bit/s (MMDVM's NXDN), RAN 1, receiving every RAN.
MODES = {
    "p25": ("P25", {"squelch": 0, "rxNac": "0xF7E", "txNac": "0x293"}),
    "nxdn": ("NXDN", {"rate9600": False, "squelch": 0, "rxRan": 0, "txRan": 1}),
}


def _q(text) -> str:
    """A YAML double-quoted string (JSON's form is valid YAML)."""
    return json.dumps(str(text), ensure_ascii=True)


def _name(text: str, limit: int = NAME_LEN) -> str:
    text = re.sub(r"[^\x20-\x7e]", "?", str(text or "")).strip()
    return text[:limit].rstrip()


def _mhz(mhz: float) -> str:
    return f"{round(float(mhz), 5):.5f} MHz"


def _tone(tone: str) -> str:
    """CTCSS "127.3" or DCS "D023N"/"D023I" as qdmr writes a sub-tone; "None" is ~."""
    t = str(tone or "").strip().upper()
    m = re.fullmatch(r"D(\d{3})([NI]?)", t)
    if m:
        return "{dcs: %s%d}" % ("-" if m.group(2) == "I" else "", int(m.group(1)))
    try:
        hz = float(t)
    except ValueError:
        return "~"
    return "{ctcss: %s Hz}" % (f"{hz:g}") if 60 <= hz <= 260 else "~"


class _Ids:
    """qdmr's ids: a prefix and a count, in table order."""

    def __init__(self, prefix: str):
        self.prefix, self.n = prefix, 0

    def next(self) -> str:
        self.n += 1
        return f"{self.prefix}{self.n}"


def _mode_channels(reflectors: dict | None, hotspot_mhz: float, hotspot_tx_mhz: float):
    """(label, [(name, talk group)], settings) for each mode with reflectors ticked."""
    out = []
    for kind, (label, settings) in MODES.items():
        rows, skipped = [], 0
        for refl in (reflectors or {}).get(kind) or []:
            try:
                number = int(str(refl.get("designator")).strip())
            except (TypeError, ValueError):
                number = -1
            if not 1 <= number <= 65535:
                skipped += 1
                continue
            mode = "NX" if kind == "nxdn" else "P25"   # NXDN and P25 reflectors share numbers and names
            rows.append((_name(f"{mode} {number} {str(refl.get('name') or '').strip()}"), number))
        if rows and hotspot_mhz:
            out.append((label, rows, settings, skipped))
    return out


def build_yaml(codeplug: Codeplug, callsign: str = "", dmr_id: int = 0, reflectors: dict | None = None,
               hotspot_mhz: float = 0.0, hotspot_tx_mhz: float = 0.0, nxdn_id: int = 0) -> tuple[str, list[str], dict]:
    """The qdmr YAML text, notes for the README, and counts."""
    notes: list[str] = []
    dmr_id = int(dmr_id or codeplug.radio_id or 0)
    callsign = _name(callsign or codeplug.radio_name or "", RADIO_NAME_LEN)

    # Contacts: the talk groups (and private calls) channels use, then P25/NXDN talk groups by number
    contact_ids, contact_lines, by_name, by_group = _Ids("cont"), [], {}, {}
    left_contacts = 0

    def add_contact(name: str, number: int, kind: str) -> str | None:
        nonlocal left_contacts
        key = (kind, number)
        if kind == "GroupCall" and key in by_group:
            return by_group[key]
        if len(contact_lines) >= CONTACTS:
            left_contacts += 1
            return None
        cid = contact_ids.next()
        contact_lines.append(f"  - dmr: {{id: {cid}, name: {_q(_name(name) or str(number))}, type: {kind}, "
                             f"number: {number}, ring: false}}")
        if kind == "GroupCall":
            by_group[key] = cid
        return cid

    for c in codeplug.contacts:
        kind = "PrivateCall" if c.call_type == "Private Call" else "GroupCall"
        by_name[c.name] = add_contact(c.name, c.dmr_id, kind)

    # RX group lists: the codeplug's own, then one for each repeater (and each hotspot zone), shared when the same
    list_ids, list_lines, list_by_name, left_lists = _Ids("grp"), [], {}, 0
    for g in codeplug.rx_groups:
        if len(list_lines) >= GROUP_LISTS:
            left_lists += 1
            continue
        members = [by_name[n] for n in g.contacts if by_name.get(n)][:GROUP_LIST_CONTACTS]
        gid = list_ids.next()
        list_by_name[g.name] = gid
        list_lines.append(f"  - {{id: {gid}, name: {_q(_name(g.name))}, contacts: [{', '.join(members)}]}}")

    # Channels, in zone order; channels in no zone go in "Other"
    by_ch = {ch.name: ch for ch in codeplug.channels}
    zoned = {n for z in codeplug.zones for n in z.channels}
    zones = [(z.name, list(z.channels)) for z in codeplug.zones]
    loose = [ch.name for ch in codeplug.channels if ch.name not in zoned]
    if loose:
        zones.append(("Other", loose))

    # A channel's station: its zone (one per repeater, or a hotspot zone) and frequencies, from its first zone
    groups_called = set(by_group.values())
    station_of: dict[str, tuple] = {}
    stations: dict[tuple, list[str]] = {}
    for zone_name, names in zones[:ZONES]:        # (zones past the radio's are left out below)
        for n in names:
            ch = by_ch.get(n)
            if (ch is None or n in station_of or ch.channel_type != "Digital" or list_by_name.get(ch.rx_group)):
                continue
            key = (zone_name, round(ch.rx_freq, 5), round(ch.tx_freq, 5), int(ch.color_code))
            station_of[n] = key
            cid = by_name.get(ch.tx_contact)
            if cid in groups_called and cid not in stations.setdefault(key, []):
                stations[key].append(cid)
    auto_list: dict[tuple, str] = {}
    same: dict[frozenset, str] = {}
    cut_lists = 0
    for key, members in stations.items():
        if len(members) < 2:            # one talk group: the channel's own is heard anyway
            continue
        if len(members) > GROUP_LIST_CONTACTS:
            cut_lists += 1
            members = members[:GROUP_LIST_CONTACTS]
        if (gid := same.get(frozenset(members))) is None:   # the same talk groups in any order: one list
            if len(list_lines) >= GROUP_LISTS:
                left_lists += 1
                continue
            gid = same[frozenset(members)] = list_ids.next()
            list_lines.append(f"  - {{id: {gid}, name: {_q(_name(key[0]))}, contacts: [{', '.join(members)}]}}")
        auto_list[key] = gid

    ch_ids, ch_lines, ch_index, left_channels = _Ids("ch"), [], {}, 0
    counts = {"DMR": 0, "FM": 0}

    def channel(ch: Channel) -> str | None:
        nonlocal left_channels
        if ch.name in ch_index:
            return ch_index[ch.name]
        if len(ch_index) >= CHANNELS:
            left_channels += 1
            return None
        cid = ch_ids.next()
        ch_index[ch.name] = cid
        common = (f"      id: {cid}\n      name: {_q(_name(ch.name))}\n"
                  f"      rxFrequency: {_mhz(ch.rx_freq)}\n      txFrequency: {_mhz(ch.tx_freq)}\n"
                  f"      power: {POWER.get(ch.power, 'High')}\n      timeout: !default \"\"\n"
                  f"      rxOnly: {'true' if ch.rx_only else 'false'}\n      vox: off\n")
        if ch.channel_type == "Digital":
            contact = by_name.get(ch.tx_contact)
            group = list_by_name.get(ch.rx_group) or auto_list.get(station_of.get(ch.name))
            ch_lines.append("  - dmr:\n" + common
                            + f"      admit: Always\n      colorCode: {int(ch.color_code)}\n"
                            + f"      timeSlot: TS{2 if ch.timeslot == 2 else 1}\n"
                            + (f"      contact: {contact}\n" if contact else "")
                            + (f"      groupList: {group}\n" if group else "")
                            + "      radioId: !default \"\"\n")
            counts["DMR"] += 1
        else:
            ch_lines.append("  - fm:\n" + common
                            + f"      admit: Always\n      bandwidth: {'Narrow' if ch.narrow else 'Wide'}\n      squelch: !default \"\"\n"
                            + f"      rxTone: {_tone(ch.ctcss_decode)}\n      txTone: {_tone(ch.ctcss_encode)}\n")
            counts["FM"] += 1
        return cid

    zone_ids, zone_lines, left_zones, cut_zones = _Ids("zone"), [], 0, 0
    for zone_name, names in zones:
        if len(zone_lines) >= ZONES:
            left_zones += 1
            continue
        members = [cid for n in names if n in by_ch and (cid := channel(by_ch[n]))]
        if len(members) > ZONE_CHANNELS:
            cut_zones += 1
            members = members[:ZONE_CHANNELS]
        zone_lines.append(f"  - {{id: {zone_ids.next()}, name: {_q(_name(zone_name))}, "
                          f"A: [{', '.join(members)}], B: []}}")

    # Hotspot zones for P25 and NXDN reflectors
    tx = hotspot_tx_mhz or hotspot_mhz
    where = (f"{hotspot_mhz:.4f} MHz (transmitting on {tx:.4f})" if tx != hotspot_mhz else f"{hotspot_mhz:.4f} MHz")
    for label, rows, settings, skipped in _mode_channels(reflectors, hotspot_mhz, hotspot_tx_mhz):
        if len(zone_lines) >= ZONES:
            notes.append(f"The HS {label} zone was left out: RadioFoundry holds {ZONES} zones.")
            continue
        block = ", ".join(f"{k}: {('true' if v else 'false') if isinstance(v, bool) else v}" for k, v in settings.items())
        members = []
        for name, number in rows[:ZONE_CHANNELS]:
            contact = add_contact(f"{label} {number}", number, "GroupCall")
            if len(ch_index) >= CHANNELS or contact is None:
                skipped += 1
                continue
            cid = ch_ids.next()
            ch_index[f"\0{label}{number}"] = cid
            ch_lines.append(
                "  - dmr:\n"
                f"      id: {cid}\n      name: {_q(name)}\n"
                f"      rxFrequency: {_mhz(hotspot_mhz)}\n      txFrequency: {_mhz(tx)}\n"
                "      power: Low\n      timeout: !default \"\"\n      rxOnly: false\n      vox: off\n"
                "      admit: Always\n      colorCode: 1\n      timeSlot: TS1\n"
                f"      contact: {contact}\n      radioId: !default \"\"\n"
                f"      radioFoundry:\n        mode: {label}\n        settings: {{{block}}}\n")
            members.append(cid)
            counts[label] = counts.get(label, 0) + 1
        skipped += max(0, len(rows) - ZONE_CHANNELS)
        if members:
            zone_lines.append(f"  - {{id: {zone_ids.next()}, name: {_q(f'HS {label}')}, "
                              f"A: [{', '.join(members)}], B: []}}")
            notes.append(f"HS {label}: {len(members)} hotspot channels on {where}, reaching each reflector by its "
                         f"talk group" + (f"; {skipped} left out" if skipped else "") + ".")

    if left_contacts:
        notes.append(f"{left_contacts} talk groups left out: RadioFoundry holds {CONTACTS} contacts.")
    if list_lines:
        notes.append(f"RX group lists: {len(list_lines)}, one for each repeater (and hotspot zone) with its talk "
                     "groups, shared by repeaters with the same ones. On any of a repeater's channels the radio "
                     "plays every one of them on that time slot; RadioFoundry plays only a channel's own talk group "
                     "and its list (hold Monitor to hear all).")
    if left_lists:
        notes.append(f"{left_lists} RX group lists left out: RadioFoundry holds {GROUP_LISTS}; their channels "
                     "hear only their own talk group.")
    if cut_lists:
        notes.append(f"{cut_lists} RX group lists kept only their first {GROUP_LIST_CONTACTS} talk groups: the "
                     "others are heard only on their own channels.")
    if left_channels:
        notes.append(f"{left_channels} channels left out: RadioFoundry holds {CHANNELS}.")
    if left_zones:
        notes.append(f"{left_zones} zones left out: RadioFoundry holds {ZONES}.")
    if cut_zones:
        notes.append(f"{cut_zones} zones kept only their first {ZONE_CHANNELS} channels.")

    lines = [
        "# CodePlugger Modified: a codeplug for RadioFoundry. Open it in the Codeplug Editor",
        "# (https://radiofoundry.org/codeplug/), Open File. It is a qdmr codeplug file.",
        "---",
        f"version: {QDMR_VERSION}",
        "settings:",
        "  defaultID: id1",
        "radioIDs:",
        f"  - dmr: {{id: id1, name: {_q(callsign or 'N0CALL')}, number: {dmr_id}}}",
        "contacts:" + ("" if contact_lines else " []"),
        *contact_lines,
        "groupLists:" + ("" if list_lines else " []"),
        *list_lines,
        "channels:" + ("" if ch_lines else " []"),
        *[l.rstrip("\n") for l in ch_lines],
        "zones:" + ("" if zone_lines else " []"),
        *zone_lines,
    ]
    # The kinds' radio-wide records (qdmr-yaml.md 3.7): your NXDN unit ID and YSF call sign
    mode_settings = []
    if 1 <= int(nxdn_id or 0) <= 65519:
        mode_settings.append(f"    NXDN: {{unitId: {int(nxdn_id)}}}")
    if callsign and re.fullmatch(r"[A-Z0-9/-]{1,10}", callsign.upper()):
        mode_settings.append(f"    YSF: {{callsign: {callsign.upper()}}}")
    if mode_settings:
        lines += ["radioFoundry:", "  modeSettings:", *mode_settings]
    lines.append("...")
    counts.update(zones=len(zone_lines), channels=len(ch_index), contacts=len(contact_lines), lists=len(list_lines))
    return "\n".join(lines) + "\n", notes, counts


def write_readme(codeplug: Codeplug, counts: dict, notes: list[str], generated: str = "") -> str:
    kinds = ", ".join(f"{counts.get(k, 0)} {k}" for k in ("DMR", "FM", "P25", "NXDN") if counts.get(k) or k in ("DMR", "FM"))
    lines = [
        "CodePlugger Modified — RadioFoundry Codeplug Instructions",
        *([f"Generated {generated}"] if generated else []),
        "=" * 57,
        "",
        f"For a radio running RadioFoundry (https://radiofoundry.org), such as a Baofeng DM-32UV.",
        f"{counts['zones']} zones, {counts['channels']} channels ({kinds}), {counts['contacts']} contacts, "
        f"{counts['lists']} RX group lists.",
        "",
        "FILES",
        "-----",
        f"  {YAML_FILE:<16} the codeplug, as a qdmr codeplug file",
        "",
        "IMPORT",
        "------",
        "1. Turn the radio on with RadioFoundry running and connect it.",
        "2. In Chrome, Edge or Opera, open https://radiofoundry.org/codeplug/ and",
        "   choose Read from Radio (this keeps the radio's own settings).",
        f"3. Open File: choose {YAML_FILE}. Its channels, zones, contacts and RX",
        "   group lists replace the ones read; check the Problems tab.",
        "4. Write to Radio. It writes only the bytes that changed.",
        "",
        "WHAT IS KEPT",
        "------------",
        "The radio's settings, VFOs and DMR ID database stay as they are. The",
        "Codeplug Editor's DMR ID Database tab fills the database from RadioID.net.",
        "The DMR ID and radio name are set from this codeplug"
        + (f" ({codeplug.radio_name}, {codeplug.radio_id})." if codeplug.radio_id else "."),
        "",
        "NOTES",
        "-----",
        f"- Names are at most {NAME_LEN} characters. A zone holds {ZONE_CHANNELS} channels and an RX group list",
        f"  {GROUP_LIST_CONTACTS} talk groups.",
        "- Hotspot channels use Low power. P25 channels send NAC 293 and hear any;",
        "  NXDN channels run at 4800 bit/s, send RAN 1 and hear every RAN, as WPSD's",
        "  defaults. Your NXDN ID is the one in step 1 when it has one; your P25 ID is",
        "  the Radio tab's (blank: your DMR ID). Without an NXDN ID, NXDN uses your DMR",
        "  ID, or 1 when that is over 65519.",
        "- RadioFoundry's P25 and NXDN on the DM-32UV are built in but not yet",
        "  checked on the air by the project (its feature matrix).",
        "- The file follows RadioFoundry's description of the qdmr codeplug file",
        "  (RadioFoundry is MIT licensed): https://radiofoundry.org/docs/spec/qdmr-yaml.html",
    ]
    if codeplug.address_book:
        lines.append("- Contacts by DMR ID aren't in this file: use the Codeplug Editor's DMR ID")
        lines.append("  Database tab instead.")
    lines += ["- " + n for n in [*codeplug.notes, *notes]]
    return "\n".join(lines) + "\n" + codeplug.details_section()


def write_zip(codeplug: Codeplug, generated: str = "", callsign: str = "", dmr_id: int = 0,
              reflectors: dict | None = None, hotspot_mhz: float = 0.0, hotspot_tx_mhz: float = 0.0,
              with_credits=lambda text: text, nxdn_id: int = 0) -> bytes:
    text, notes, counts = build_yaml(codeplug, callsign, dmr_id, reflectors, hotspot_mhz, hotspot_tx_mhz, nxdn_id)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("README.txt", with_credits(write_readme(codeplug, counts, notes, generated)))
        zf.writestr(YAML_FILE, text)
    return buf.getvalue()
