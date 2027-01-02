from dataclasses import dataclass, field
from typing import Optional


@dataclass
class Talkgroup:
    id: int
    timeslot: int           # 1 or 2
    description: str = ""


@dataclass
class Repeater:
    callsign: str
    city: str
    state: str
    country: str
    rx_freq: float          # MHz
    offset: float           # signed offset in MHz, e.g. +5.0 or -0.600
    color_code: int
    network: str            # e.g. "BrandMeister", "DMR-MARC", "ChicagoLand-CC"
    status: str             # "on-air", "off-air", etc.
    talkgroups: list[Talkgroup] = field(default_factory=list)
    locator: Optional[int] = None
    lat: Optional[float] = None  # the repeater's own coordinates, when its list has them
    lon: Optional[float] = None
    nedecn: str = ""        # "listed": on NEDECN's own list; "not listed": RadioID says NEDECN but NEDECN does not
    listed_by: str = ""     # "RepeaterBook", "RepeaterBook + RadioID"; blank: RadioID (or NEDECN) alone
    tg_source: str = ""     # where the talkgroups came from: "BrandMeister", "NEDECN", "RadioID"; blank: none known

    @property
    def tx_freq(self) -> float:
        return round(self.rx_freq + self.offset, 5)


@dataclass
class Contact:
    """A digital contact (talkgroup or private call) for the contacts list."""
    name: str       # exactly as referenced by Channel.tx_contact
    dmr_id: int
    call_type: str  # "Group Call" or "Private Call"


@dataclass
class Channel:
    name: str           # max 16 chars
    channel_type: str   # "Digital" or "Analog"
    rx_freq: float
    tx_freq: float
    color_code: int     # 0 for analog
    timeslot: int       # 1 or 2
    tx_contact: str     # must exactly match a Contact.name
    rx_group: str       # must exactly match an RXGroup.name, or "" for analog
    power: str = "High"
    tx_admit: str = "Channel Idle"  # DM-32 wire value; "Allow TX" transmits regardless
    squelch: int = 3
    dmr_id: str = ""    # user callsign string

    # Analog-only fields
    ctcss_decode: str = "None"
    ctcss_encode: str = "None"
    narrow: bool = False          # 12.5 kHz FM
    # Receive only: the radio can't transmit on it (RadioReference's scanner channels)
    rx_only: bool = False
    # WaveX only: record fields that replace the FM/DMR ones (P25, NXDN or AM channels); other exports leave it out
    wavex: dict | None = None


@dataclass
class RXGroup:
    name: str
    contacts: list[str]  # Contact.name values, max 32


@dataclass
class Zone:
    name: str
    channels: list[str]  # Channel.name values, max 64


@dataclass
class CodeplugRequest:
    dmr_id: int
    callsign: str           # populated from RadioID lookup
    city: str
    state: str
    country: str = "United States"
    networks: list[str] = field(default_factory=lambda: ["BrandMeister", "DMR-MARC"])
    max_repeaters: int = 25
    tx_power: str = "High"
    # Hotspot config
    include_hotspot: bool = True
    hotspot_freq: float = 433.550   # the hotspot's output: the radio listens here
    hotspot_tx_freq: float = 0.0    # the hotspot's input, where the radio transmits; 0: simplex, the same as hotspot_freq

    @property
    def hotspot_tx(self) -> float:
        return self.hotspot_tx_freq or self.hotspot_freq
    hotspot_talkgroup_ids: list[int] = field(default_factory=list)
    hotspot_slots: dict[int, int] = field(default_factory=dict)   # a duplex hotspot's slot per talkgroup (WPSD)
    name_length: int = 12  # characters in channel, zone and talkgroup names (8-16)


@dataclass
class Codeplug:
    contacts: list[Contact]
    rx_groups: list[RXGroup]
    channels: list[Channel]
    zones: list[Zone]
    address_book: list[dict] = field(default_factory=list)  # people, for digital_contacts.csv
    address_book_left_out: int = 0  # people chosen but left out: more than the radio holds
    notes: list[str] = field(default_factory=list)  # for the README's NOTES, such as talkgroups left out
    # RepeaterBook's details of the repeaters in the codeplug (nodes, emergency nets, use, notes, its page): README lines
    repeater_details: list[str] = field(default_factory=list)
    # The GMRS repeaters from the user's myGMRS exports: README lines, with the listening-only warning
    gmrs_details: list[str] = field(default_factory=list)
    # Talkgroup names for WaveX beyond the DMR contacts: {"type": "P25" | "DMR" | "NXDN", "number", "name"}
    # (a RadioReference trunked system's talkgroups)
    tg_names: list[dict] = field(default_factory=list)

    def details_section(self) -> str:
        """The README's REPEATER DETAILS and GMRS sections ("" when there are none)."""
        out = ""
        if self.repeater_details:
            out += ("\n\nREPEATER DETAILS (Data courtesy of RepeaterBook.com)\n"
                    "----------------------------------------------------\n" + "\n".join(self.repeater_details) + "\n")
        if self.gmrs_details:
            out += ("\n\nGMRS REPEATERS (from your own myGMRS.com exports): LISTEN ONLY\n"
                    "--------------------------------------------------------------\n"
                    "GMRS is not an amateur band. Transmitting on it needs an FCC GMRS licence and a\n"
                    "radio certified for GMRS (Part 95E); the DM-32UV is sold as an amateur radio. These\n"
                    "channels are for monitoring. Zones: GMRS, GMRS2 ...\n"
                    + "\n".join(self.gmrs_details) + "\n")
        return out

    # The radio's own DMR ID, exported as dmr_id.csv.  Channel.dmr_id is a
    # *name* reference into that table, so the two must stay in sync.
    radio_id: int = 0
    radio_name: str = ""

    # Radio limits for DM-32UV
    MAX_CHANNELS = 1000
    MAX_ZONES = 250
    MAX_CONTACTS = 1000
    MAX_RX_GROUPS = 250
    MAX_CHANNELS_PER_ZONE = 64
    MAX_CONTACTS_PER_GROUP = 32

    def validate(self) -> list[str]:
        warnings = []
        if len(self.channels) > self.MAX_CHANNELS:
            warnings.append(f"Channel count {len(self.channels)} exceeds radio limit {self.MAX_CHANNELS}")
        if len(self.zones) > self.MAX_ZONES:
            warnings.append(f"Zone count {len(self.zones)} exceeds radio limit {self.MAX_ZONES}")
        if len(self.contacts) > self.MAX_CONTACTS:
            warnings.append(f"Contact count {len(self.contacts)} exceeds radio limit {self.MAX_CONTACTS}")
        if len(self.rx_groups) > self.MAX_RX_GROUPS:
            warnings.append(f"RX group count {len(self.rx_groups)} exceeds radio limit {self.MAX_RX_GROUPS}")
        for z in self.zones:
            if len(z.channels) > self.MAX_CHANNELS_PER_ZONE:
                warnings.append(f"Zone '{z.name}' has {len(z.channels)} channels, max is {self.MAX_CHANNELS_PER_ZONE}")
        for g in self.rx_groups:
            if len(g.contacts) > self.MAX_CONTACTS_PER_GROUP:
                warnings.append(f"RX group '{g.name}' has {len(g.contacts)} contacts, max is {self.MAX_CONTACTS_PER_GROUP}")
        if not self.radio_name:
            warnings.append("Codeplug has no radio_name set; channels will fail to bind to Radio ID in CPS")
        for ch in self.channels:
            if not ch.dmr_id:
                warnings.append(f"Channel '{ch.name}' has empty DMR ID")
            elif self.radio_name and ch.dmr_id != self.radio_name:
                warnings.append(f"Channel '{ch.name}' DMR ID '{ch.dmr_id}' does not match radio_name '{self.radio_name}'")
        return warnings
