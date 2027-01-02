"""
Core codeplug builder.

Takes a CodeplugRequest and produces a Codeplug containing the four
lists needed for DM-32UV CSV import:
    contacts  →  Digital Contacts
    rx_groups →  Digital RX Group Lists
    channels  →  Channels
    zones     →  Zones
"""

import re
from .models import Channel, Codeplug, CodeplugRequest, Contact, Repeater, RXGroup, Talkgroup, Zone
from .dvref import network_key as dvref_network_key
from .defaults import (
    BM_HOTSPOT_TGS,
    PRIVATE_CALL_TGS,
    defaults_for_network,
    network_prefix,
    network_style,
    tg_abbrev,
)


# ---------------------------------------------------------------------------
# Name generation helpers
# ---------------------------------------------------------------------------

# Default limit for channel names, zone names, and contact/talkgroup names. The DM-32UV
# allows 16; 12 is the default because it keeps names readable on the radio LCD. The user
# can choose 8-16 (CodeplugRequest.name_length).
# Note: RX group names are capped at 11 by a separate CPS bug (see make_rx_group_name).
MAX_NAME_LEN = 12
MIN_NAME_LEN, RADIO_NAME_LEN = 8, 16
ZONE_NAME_LEN = 16   # zone names, in both CPSs and WaveX (owner 2026-12-31: zones use all 16)

# US state abbreviations used in contact names
_STATE_ABBREV: dict[str, str] = {
    "Alabama": "AL", "Alaska": "AK", "Arizona": "AZ", "Arkansas": "AR",
    "California": "CA", "Colorado": "CO", "Connecticut": "CT",
    "Delaware": "DE", "Florida": "FL", "Georgia": "GA", "Hawaii": "HI",
    "Idaho": "ID", "Illinois": "IL", "Indiana": "IN", "Iowa": "IA",
    "Kansas": "KS", "Kentucky": "KY", "Louisiana": "LA", "Maine": "ME",
    "Maryland": "MD", "Massachusetts": "MA", "Michigan": "MI",
    "Minnesota": "MN", "Mississippi": "MS", "Missouri": "MO",
    "Montana": "MT", "Nebraska": "NE", "Nevada": "NV",
    "New Hampshire": "NH", "New Jersey": "NJ", "New Mexico": "NM",
    "New York": "NY", "North Carolina": "NC", "North Dakota": "ND",
    "Ohio": "OH", "Oklahoma": "OK", "Oregon": "OR",
    "Pennsylvania": "PA", "Rhode Island": "RI", "South Carolina": "SC",
    "South Dakota": "SD", "Tennessee": "TN", "Texas": "TX", "Utah": "UT",
    "Vermont": "VT", "Virginia": "VA", "Washington": "WA",
    "West Virginia": "WV", "Wisconsin": "WI", "Wyoming": "WY",
    "District of Columbia": "DC",
}


# Towns whose names are too long to read once cut to fit, and the short form people use.
SHORT_TOWNS: dict[str, str] = {
    "northampton": "NoHo",
    "springfield": "Spfld",
}


def town_name(city: str) -> str:
    """
    The town as it should read on the radio: "OTIS" becomes "Otis" (some lists use all capitals),
    and a town in SHORT_TOWNS becomes its short form ("Northampton" is "NoHo").
    Short capitals such as "NYC" are left alone.
    """
    words = []
    for word in re.split(r"(\W+)", city.strip()):
        if len(word) > 3 and word.isalpha() and word.isupper():
            word = word.capitalize()
        words.append(SHORT_TOWNS.get(word.casefold(), word))
    return "".join(words)


def _city_abbrev(city: str, max_len: int = 9) -> str:
    """Produce a city abbreviation ≤ max_len chars (strip spaces/punctuation)."""
    clean = re.sub(r"['\-\. ]", "", town_name(city))
    return clean[:max_len]


def town_code(city: str) -> str:
    """Three capitals for a town (owner's naming, 2026-12-31): the first letter and the next consonants
    ("Holyoke" HLY, "Agawam" AGW, "Worcester" WRC); several words give their initials first ("East Longmeadow" ELN)."""
    words = re.findall(r"[A-Za-z]+", city or "")
    if not words:
        return ""
    if len(words) > 1:
        code = "".join(w[0] for w in words[:3])
        rest = words[-1][1:]
    else:
        code, rest = words[0][0], words[0][1:]
    code += "".join(c for c in rest if c.lower() not in "aeiou")
    if len(code) < 3:   # "Ware", "Lee": the rest of the letters
        code += "".join(c for c in (words[-1][1:]) if c not in code[1:])
    return code[:3].upper()


def callsign_name(callsign: str, city: str, rx: float, width: int = MAX_NAME_LEN, min_digits: int = 3) -> str:
    """A repeater channel's name: call sign, town code, then as many of the frequency's digits as fit,
    e.g. "W1TOM HLY14694" for W1TOM in Holyoke on 146.940 (owner's request, 2026-12-31)."""
    digits = f"{rx:.4f}".replace(".", "").rstrip("0")
    call = callsign.strip().upper()
    head = f"{call} {town_code(city)}"
    if len(head) + min_digits > width:   # too narrow for the town and the digits: the call sign and the frequency
        head = f"{call} "
    return (head + digits)[:width]


def hotspot_slot(req, tg_id: int, slots: dict | None = None) -> int:
    """The slot a hotspot channel uses: 2, or on a duplex hotspot the one the hotspot carries the talkgroup on."""
    duplex = req.hotspot_tx_freq and req.hotspot_tx_freq != req.hotspot_freq
    slot = (req.hotspot_slots if slots is None else slots).get(tg_id, 2) if duplex else 2
    return slot if slot in (1, 2) else 2


def dmr_channel_name(callsign: str, site: str, tg: str, width: int = MAX_NAME_LEN) -> str:
    """A DMR repeater channel: call sign, town code (or the frequency, when the call sign has several repeaters in
    the town) and talk group: "N1WW GRD MA", "N1WW GRD TAC310"; squeezed to "N1WW GRDSKYWARN" and then
    "N1WW SKYWARN" when it doesn't fit (owner's choice, 2026-12-31)."""
    call = callsign.strip().upper()
    for name in ([f"{call} {site} {tg}", f"{call} {site}{tg}"] if site else []) + [f"{call} {tg}"]:
        if len(name) <= width:
            return name
    return f"{call} {tg}"[:width]


def freq_start(rx: float, places: int) -> str:
    """The frequency cut, not rounded, to this many decimals: 441.325 gives "441", "441.3", "441.32"."""
    text = f"{rx:.4f}"
    point = text.index(".")
    return text[:point + 1 + places] if places else text[:point]


def freq_label(rx: float, others: list[float]) -> str:
    """
    The start of a frequency, long enough to tell it from the town's other repeaters:
    "443" when it is the only one in that MHz, "443.3" when another is in 443.
    """
    others = [round(f, 4) for f in others if round(f, 4) != round(rx, 4)]
    places = next((n for n in range(5) if all(freq_start(rx, n) != freq_start(f, n) for f in others)), 4)
    label = freq_start(rx, places)
    return label.rstrip("0").rstrip(".") if "." in label else label


def _freq_suffix(rx_freq: float) -> str:
    """Return the 3-digit fractional suffix used in channel names, e.g. '975'."""
    frac = round(rx_freq % 1 * 1000) % 1000
    return f"{frac:03d}"


def _fit(city: str, freq: str, end: str, width: int = MAX_NAME_LEN) -> str:
    """{city}{freq}{end} in width chars, shortening the town first, then the decimal point."""
    if len(freq) + len(end) >= width:
        freq = freq.replace(".", "")
    city_part = _city_abbrev(city, max(1, width - len(freq) - len(end)))
    return (city_part + freq + end)[:width]


def make_channel_name(city: str, freq: str, tg_id: int, timeslot: int, tg_desc: str = "",
                      width: int = MAX_NAME_LEN, own_name: bool = False) -> str:
    """
    Build a channel name ≤ MAX_NAME_LEN chars: {city}{freq} {tg}, e.g. "Gunst443 WW".
    freq is the start of the frequency from freq_label, or "" when the town has one repeater.
    """
    return _fit(city, freq, " " + tg_abbrev(tg_id, tg_desc, own_name), width)   # 1 + ≤7 chars


def make_zone_name(city: str, freq: str, network: str, width: int = MAX_NAME_LEN) -> str:
    """Zone name ≤ MAX_NAME_LEN chars: {city}{freq} {network}, e.g. "Gunsto443 BM"."""
    return _fit(city, freq, " " + network_prefix(network), width)


def make_rx_group_name(city: str, rx_freq: float, network: str,
                       use_freq: bool = True) -> str:
    """
    RX Group name — hard limit of 11 chars.

    The DM-32UV CPS silently drops any RX Group reference whose name
    exceeds 11 characters, writing None to the channel instead.

    Format with freq:   {city}{freq}{prefix_short}  e.g. 'Chi975BM'
    Format without:     {city} {prefix}              e.g. 'Skokie BM'
    """
    prefix = network_prefix(network)  # 'BM', 'DM', 'NE'...
    MAX = 11

    if use_freq:
        freq_str = _freq_suffix(rx_freq)          # 3 digits
        # No spaces — pack city+freq+prefix into ≤11 chars
        avail_city = MAX - len(freq_str) - len(prefix)
        city_part = _city_abbrev(city, max(1, avail_city))
        name = city_part + freq_str + prefix
    else:
        # {city} {prefix}
        avail_city = MAX - 1 - len(prefix)        # 1 for space
        city_part = _city_abbrev(city, max(1, avail_city))
        name = f"{city_part} {prefix}"

    return name[:MAX]


# ---------------------------------------------------------------------------
# Contact name construction
# ---------------------------------------------------------------------------

def make_contact_name(prefix: str, tg_id: int, tg_desc: str = "", width: int = MAX_NAME_LEN,
                      own_name: bool = False) -> str:
    """
    Build a contact/talkgroup name ≤ MAX_NAME_LEN chars.

    The ID is appended only for short abbreviations (≤3 chars, e.g. WW, NA, IL)
    that need the number for disambiguation.  Longer abbreviations are real words
    that identify themselves ("Parrot", "Disc", "TriSt") — no ID needed.
    Exception: abbreviations that already encode the ID ("TAC310") skip it via
    the endsWith check, regardless of length.
    """
    abbr = tg_abbrev(tg_id, tg_desc, own_name)
    if abbr.endswith(str(tg_id)) or len(abbr) > 3:
        name = f"{prefix} {abbr}"
    else:
        name = f"{prefix} {abbr} {tg_id}"
    return name[:width]


_TRAILING = {"of", "the", "and", "for", "&", "-", "+"}


def _code_states(text: str) -> str:
    """ "New York TAC" gives "NY TAC"."""
    for state in sorted(_STATE_ABBREV, key=len, reverse=True):  # "West Virginia" before "Virginia"
        text = re.sub(rf"\b{state}\b", _STATE_ABBREV[state], text, flags=re.I)
    return text


_COMPASS = re.compile(r"\b(north|south)[\s-]*(east|west)(?:ern)?\b-?", re.I)
_AMERICA = re.compile(r"\b(north|south|central)\s+(america)\b", re.I)


def _code_compass(text: str) -> str:
    """ "Northeast Utah" gives "NE Utah"; "South-East-Florida" and "Southeastern Idaho" give "SE ...";
    "North America" gives "N America", so it isn't cut to a bare "North"."""
    text = _COMPASS.sub(lambda m: f"{m[1][0]}{m[2][0]} ".upper(), text)
    text = _AMERICA.sub(lambda m: f"{m[1][0].upper()} {m[2]}", text)
    return re.sub(r"\s+", " ", text).strip()


# Hotspot talkgroups are named for their network, like a repeater's: "BM North America". The hotspot
# zones ("HS Wide Area") say they are for the hotspot. Every hotspot talkgroup is on BrandMeister for now.
HOTSPOT_NETWORK = "BrandMeister"
HOTSPOT_PREFIX = network_prefix(HOTSPOT_NETWORK)


def _fit_words(words: list[str], width: int, prefix: str = HOTSPOT_PREFIX) -> tuple[str, bool]:
    """ The prefix and as many whole words as fit; True when all of them did."""
    name, used = prefix, 0
    for word in words:
        if len(name) + 1 + len(word) > width:
            break
        name, used = f"{name} {word}", used + 1
    while used > 1 and name.rsplit(" ", 1)[1].lower() in _TRAILING:  # not "BM Kings of"
        name, used = name.rsplit(" ", 1)[0], used - 1
    return name, used == len(words)


def make_hotspot_full_name(tg_id: int, description: str, width: int = MAX_NAME_LEN,
                           prefix: str = HOTSPOT_PREFIX, us: bool | None = None) -> str:
    """
    A hotspot name from BrandMeister's whole name, as many words as fit: "Amateur Radio" gives
    "BM Amateur Radio". Hotspot channels carry no town, so they have room. When a US name doesn't
    fit, states become codes: "New Hampshire North" gives "BM NH North". Without a name, the number.
    """
    text = re.sub(r"\(.*?\)|[*']", "", description or "")
    before, _, after = (re.split(r"\s+([-\u2013\u2014])\s+", text, maxsplit=1) + ["", ""])[:3]
    if after and len(before.strip()) <= 3:  # "USA - Area 1" keeps "Area 1"; "Alaska - 10 Minute Limit" doesn't
        text = f"{before} {after}"
    else:
        text = before
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9&.+-]*", text)
    if not words:
        return make_contact_name(prefix, tg_id, "", width)
    name, whole = _fit_words(words, width, prefix)
    joined = " ".join(words)
    if us is None:  # BrandMeister's US talkgroups start with 31; other networks number theirs as they like
        us = str(tg_id).startswith("31")
    if not whole:
        # Shorter forms, until one fits whole: "NorthEast MS" and "Northeast Utah" must not both be "BM Northeast"
        tries = [_code_compass(joined)] + ([_code_states(joined), _code_states(_code_compass(joined))] if us else [])
        for coded in dict.fromkeys(t for t in tries if t != joined):
            shorter, fits = _fit_words(coded.split(), width, prefix)
            if fits and len(shorter) > len(prefix) + 3:  # a bare "BM NH" gets its number below
                return shorter
        if us:
            coded = _code_states(joined)
            if coded != joined:
                name, _ = _fit_words(coded.split(), width, prefix)
                if len(name) <= len(prefix) + 3:  # only "BM NH" fits
                    return make_contact_name(prefix, tg_id, description, width)
    return name if name != prefix else f"{prefix} {words[0]}"[:width]


def make_hotspot_contact_name(tg_id: int, width: int = MAX_NAME_LEN, prefix: str = HOTSPOT_PREFIX) -> str:
    """Build a hotspot contact/channel name ≤ width chars."""
    abbr = tg_abbrev(tg_id)
    if abbr.endswith(str(tg_id)) or len(abbr) > 3:
        return f"{prefix} {abbr}"[:width]
    return f"{prefix} {abbr} {tg_id}"[:width]


# ---------------------------------------------------------------------------
# Main builder
# ---------------------------------------------------------------------------

class CodeplugBuilder:
    def __init__(self, request: CodeplugRequest, bm_talkgroups: dict[int, str] | None = None,
                 dvref_names: dict[str, dict[int, str]] | None = None):
        self.req = request
        self.width = max(MIN_NAME_LEN, min(RADIO_NAME_LEN, request.name_length))
        self.zone_width = ZONE_NAME_LEN   # zone names: the radio's and WaveX's 16, whatever the channel name length
        self.bm_talkgroups: dict[int, str] = bm_talkgroups or {}
        self.dvref_names = dvref_names or {}  # {dvref.network_key: {talkgroup: name}}
        self._contacts: dict[str, Contact] = {}  # name → Contact (deduplication)
        self._names: dict[tuple[str, int], str] = {}  # (network prefix, talkgroup) → contact name
        self._rx_groups: list[RXGroup] = []
        self._channels: list[Channel] = []
        self._channel_names: set[str] = set()
        self._zones: list[Zone] = []
        self._zone_names: set[str] = set()
        self.hotspot_channels: list[str] = []

    def build(self, repeaters: list[Repeater]) -> Codeplug:
        # Sort by city for predictable output; stable within a city by frequency
        repeaters_sorted = sorted(repeaters, key=lambda r: (r.city, r.rx_freq))

        # Detect cities with multiple repeaters (need freq suffix in names)
        # Towns match whatever their capitals: one listing may say "OTIS", another "Otis".
        city_counts: dict[str, int] = {}
        for r in repeaters_sorted:
            city_counts[r.city.casefold()] = city_counts.get(r.city.casefold(), 0) + 1

        town_freqs: dict[str, list[float]] = {}
        for r in repeaters_sorted:
            town_freqs.setdefault(r.city.casefold(), []).append(r.rx_freq)

        # One call sign with several repeaters in a town (N1ATP Otis 447, 448, 449): its channels name the frequency
        call_freqs: dict[tuple, list[float]] = {}
        for r in repeaters_sorted:
            call_freqs.setdefault(((r.callsign or "").upper(), r.city.casefold()), []).append(r.rx_freq)

        for rep in repeaters_sorted:
            town = rep.city.casefold()
            freq = freq_label(rep.rx_freq, town_freqs[town]) if city_counts[town] > 1 else ""
            same = call_freqs[((rep.callsign or "").upper(), town)]
            site = freq_label(rep.rx_freq, same).replace(".", "") if len(same) > 1 else town_code(rep.city)
            self._process_repeater(rep, freq, site)

        if self.req.include_hotspot and self.req.hotspot_talkgroup_ids:
            self._build_hotspot_zone()

        # Renumber everything 1-based
        contacts = list(self._contacts.values())
        codeplug = Codeplug(
            contacts=contacts,
            rx_groups=self._rx_groups,
            channels=self._channels,
            zones=self._zones,
            radio_id=self.req.dmr_id,
            radio_name=self.req.callsign,
        )
        return codeplug

    # -----------------------------------------------------------------------

    def _contact_name(self, prefix: str, tg_id: int, desc: str, own_name: bool = False,
                      name: str = "", key: str = "") -> str:
        """
        Contact name that always leads to tg_id. Different talkgroups can shorten
        to the same name ("Region 1", "Region 2"); later ones are named by ID.
        key keeps hotspot names apart from the same network's repeater names.
        """
        key = (key or prefix, tg_id)
        if key in self._names:  # one name per network and number, however lists spell it
            return self._names[key]
        name = name or make_contact_name(prefix, tg_id, desc, self.width, own_name)
        # Names differing only in capitals count as taken: radios and WaveX tell them apart badly
        taken = next((c for c in self._contacts.values() if c.name.casefold() == name.casefold()), None)
        if taken is not None and taken.dmr_id != tg_id:
            # "BM JOTA" is taken by another talkgroup: add the number, shortening the name to make room
            number = f" {tg_id}"
            room = self.width - len(number)
            if str(tg_id).startswith("31"):  # "BM NY TAC 31431", not "BM New 31431"
                name = _code_states(name)
            cut = name[:room].rsplit(" ", 1)[0] if len(name) > room and " " in name[:room] else name[:room]
            if cut == prefix:  # one long word: cut inside it
                cut = name[:room]
            longer = cut.rstrip() + number
            free = longer.casefold() not in {n.casefold() for n in self._contacts}
            name = longer if free and len(longer) > len(prefix) + len(number) \
                else f"{prefix}{number}"[:self.width]
        self._names[key] = name
        return name

    def _tg_desc(self, rep: Repeater, tg, own: bool) -> str:
        """
        A talkgroup's name, from the network's own list first: BrandMeister's for BrandMeister numbering,
        NEDECN's pages for repeaters on NEDECN's list. DVRef is the fallback, and RadioID's label comes last.
        """
        bm_name = self.bm_talkgroups.get(tg.id, "")
        from_dvref = self.dvref_names.get(dvref_network_key(rep.network), {}).get(tg.id, "")
        if not own:
            return bm_name or from_dvref or tg.description
        if rep.nedecn == "listed":  # its talkgroups and their names came from its NEDECN page
            return tg.description or from_dvref or bm_name
        return from_dvref or tg.description or bm_name

    def _process_repeater(self, rep: Repeater, freq: str, site: str = "") -> None:
        """Build contacts, RX group, channels, and zone for one repeater."""
        prefix = network_prefix(rep.network)
        # Networks with their own numbering (NEDECN, CT-ARES...) keep their own talkgroup names,
        # and have no BrandMeister parrot or disconnect.
        style = network_style(rep.network)
        own = style != "BM"

        # Use API talkgroups if available, otherwise fall back to network defaults
        tgs = rep.talkgroups if rep.talkgroups else defaults_for_network(rep.network)

        if not tgs:
            return  # Nothing to program

        # --- Contacts ---
        contact_names: list[str] = []
        for tg in tgs:
            desc = self._tg_desc(rep, tg, own)
            cname = self._contact_name(prefix, tg.id, desc, own)
            if cname not in self._contacts:
                self._contacts[cname] = Contact(
                    name=cname,
                    dmr_id=tg.id,
                    # BrandMeister's parrot answers only a private call; NEDECN's is a group call
                    call_type="Private Call" if tg.id in PRIVATE_CALL_TGS and style == "BM" else "Group Call",
                )
            if cname not in contact_names:
                contact_names.append(cname)

        zone_name = make_zone_name(rep.city, freq, rep.network, self.zone_width)
        if (rep.callsign or "").strip():   # "N1WW GRD145 NE": call sign, town code, frequency, network
            end = " " + network_prefix(rep.network)
            zone_name = callsign_name(rep.callsign, rep.city, rep.rx_freq, self.zone_width - len(end), min_digits=2) + end

        # --- RX Group (one per repeater, one contact per talkgroup) ---
        # Currently unused: a single shared RX group works fine when GroupCall
        # Match is Off (the radio hears all traffic on freq/CC/timeslot).
        # Uncomment to generate per-repeater RX groups for GroupCall Match = On.
        #
        # rx_group_name = make_rx_group_name(rep.city, rep.rx_freq, rep.network, use_freq)
        # rx_group = RXGroup(
        #     name=rx_group_name,
        #     contacts=contact_names[:32],
        # )
        # self._rx_groups.append(rx_group)

        # --- Channels (one per talkgroup) ---
        channel_names: list[str] = []
        tg_ids_seen: set[int] = set()
        for tg in tgs:
            desc = self._tg_desc(rep, tg, own)
            cname = self._contact_name(prefix, tg.id, desc, own)
            ch_name = (dmr_channel_name(rep.callsign, site, tg_abbrev(tg.id, desc, own), self.width)
                       if (rep.callsign or "").strip()
                       else make_channel_name(rep.city, freq, tg.id, tg.timeslot, desc, self.width, own))

            # Disambiguate duplicate channel names (shouldn't happen normally)
            base = ch_name
            counter = 2
            while ch_name in self._channel_names:
                ch_name = base[:self.width - len(str(counter))] + str(counter)
                counter += 1

            ch = Channel(
                name=ch_name,
                channel_type="Digital",
                rx_freq=rep.rx_freq,
                tx_freq=rep.tx_freq,
                color_code=rep.color_code,
                timeslot=tg.timeslot,
                tx_contact=cname,
                rx_group="None",
                power=self.req.tx_power,
                dmr_id=self.req.callsign,
            )
            self._channels.append(ch)
            self._channel_names.add(ch_name)
            channel_names.append(ch_name)
            tg_ids_seen.add(tg.id)

        # --- Disconnect channel (TG 4000) ---
        # Always add a disconnect channel unless TG 4000 is already present.
        # TG 4000 is "Disconnect" in the BrandMeister catalog and disconnects
        # reflectors/talkgroups on both BrandMeister and DMR-MARC.
        DISCONNECT_TG = 4000
        if DISCONNECT_TG not in tg_ids_seen and style in ("BM", "MARC"):
            disc_cname = self._contact_name(prefix, DISCONNECT_TG, "Disconnect")
            if disc_cname not in self._contacts:
                self._contacts[disc_cname] = Contact(
                    name=disc_cname,
                    dmr_id=DISCONNECT_TG,
                    call_type="Group Call",
                )
            disc_ch_name = (dmr_channel_name(rep.callsign, site, tg_abbrev(DISCONNECT_TG, "Disconnect"), self.width)
                            if (rep.callsign or "").strip()
                            else make_channel_name(rep.city, freq, DISCONNECT_TG, 2, "Disconnect", self.width))
            # Disambiguate
            base = disc_ch_name
            counter = 2
            while disc_ch_name in self._channel_names:
                disc_ch_name = base[:self.width - len(str(counter))] + str(counter)
                counter += 1

            self._channels.append(Channel(
                name=disc_ch_name,
                channel_type="Digital",
                rx_freq=rep.rx_freq,
                tx_freq=rep.tx_freq,
                color_code=rep.color_code,
                timeslot=2,
                tx_contact=disc_cname,
                rx_group="None",
                power=self.req.tx_power,
                dmr_id=self.req.callsign,
            ))
            self._channel_names.add(disc_ch_name)
            channel_names.append(disc_ch_name)

        # --- Zone ---
        base_zone = zone_name
        z_counter = 2
        while zone_name in self._zone_names:
            zone_name = base_zone[:self.zone_width - len(str(z_counter))] + str(z_counter)
            z_counter += 1
        self._zone_names.add(zone_name)
        self._zones.append(Zone(name=zone_name, channels=channel_names[:64]))

    # -----------------------------------------------------------------------

    def _build_hotspot_zone(self) -> None:
        """Add a Hotspot zone using the user-selected talkgroups."""
        rx_freq = self.req.hotspot_freq  # a duplex hotspot works like a repeater: listen on its output,
        tx_freq = self.req.hotspot_tx    # transmit on its input (the same frequency on a simplex hotspot)

        contact_names: list[str] = []
        channel_names: list[str] = []
        hs_tg_ids_seen: set[int] = set()

        for tg_id in self.req.hotspot_talkgroup_ids:
            # Named from BrandMeister's catalog, and never sharing a name with another number
            bm_name = self.bm_talkgroups.get(tg_id, "")
            cname = self._contact_name(HOTSPOT_PREFIX, tg_id, bm_name, key="hotspot",
                                       name=make_hotspot_full_name(tg_id, bm_name, self.width))
            if cname not in self._contacts:
                self._contacts[cname] = Contact(
                    name=cname,
                    dmr_id=tg_id,
                    call_type="Private Call" if tg_id in PRIVATE_CALL_TGS else "Group Call",
                )
            if cname not in contact_names:
                contact_names.append(cname)

            ch_name = cname  # hotspot channel name matches contact name
            if ch_name not in self._channel_names:
                self._channels.append(Channel(
                    name=ch_name,
                    channel_type="Digital",
                    rx_freq=rx_freq,
                    tx_freq=tx_freq,
                    color_code=1,
                    timeslot=hotspot_slot(self.req, tg_id),
                    tx_contact=cname,
                    rx_group="None",
                    power="Low",
                    tx_admit="Allow TX",
                    dmr_id=self.req.callsign,
                ))
                self._channel_names.add(ch_name)
                channel_names.append(ch_name)
            hs_tg_ids_seen.add(tg_id)

        # --- Hotspot disconnect channel (TG 4000) ---
        DISCONNECT_TG = 4000
        if DISCONNECT_TG not in hs_tg_ids_seen:
            disc_cname = make_hotspot_contact_name(DISCONNECT_TG, self.width)
            if disc_cname not in self._contacts:
                self._contacts[disc_cname] = Contact(
                    name=disc_cname,
                    dmr_id=DISCONNECT_TG,
                    call_type="Group Call",
                )
            disc_ch_name = disc_cname  # same naming convention
            if disc_ch_name not in self._channel_names:
                self._channels.append(Channel(
                    name=disc_ch_name,
                    channel_type="Digital",
                    rx_freq=rx_freq,
                    tx_freq=tx_freq,
                    color_code=1,
                    timeslot=2,
                    tx_contact=disc_cname,
                    rx_group="None",
                    power="Low",
                    tx_admit="Allow TX",
                    dmr_id=self.req.callsign,
                ))
                self._channel_names.add(disc_ch_name)
                channel_names.append(disc_ch_name)

        if not channel_names:
            return

        # hs_rx_group = RXGroup(name="Hotspot", contacts=contact_names[:32])
        # self._rx_groups.append(hs_rx_group)
        self._zone_names.add("Hotspot")
        self._zones.append(Zone(name="Hotspot", channels=channel_names[:64]))
        # Every hotspot channel, for the web app to split into category zones of up to 64
        self.hotspot_channels = channel_names
