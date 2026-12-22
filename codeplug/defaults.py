"""
Default talkgroup lists used when a repeater has no TG data in RadioID.net.
Also contains the full Brandmeister TG catalog for hotspot zone generation.
"""

import re

from .models import Talkgroup


# ---------------------------------------------------------------------------
# TG abbreviations for channel name generation (max 6 chars)
# ---------------------------------------------------------------------------
TG_ABBREV: dict[int, str] = {
    1:     "Loc1",    # BM Local 1 / MARC WW 1
    2:     "Clstr",   # BM/MARC Cluster
    3:     "NA",      # MARC NA
    8:     "TriSt",   # MARC TriState / BM Regional
    9:     "Local",   # BM Local 9 / MARC Talk 9
    13:    "WWEng",   # MARC WW English
    33:    "TG33",
    81:    "TriSt",   # Tristate
    85:    "FRRL",
    88:    "TG88",
    91:    "WW",      # BM Worldwide
    93:    "NA",      # BM North America
    98:    "Test",
    99:    "TG99",
    113:   "Eng",
    123:   "Eng",
    260:   "TG260",
    310:   "TAC310",
    311:   "TAC311",
    312:   "TAC312",
    313:   "TAC313",
    314:   "TAC314",
    315:   "TAC315",
    316:   "TAC316",
    317:   "TAC317",
    318:   "TAC318",
    319:   "TAC319",
    401:   "Kazakh",
    438:   "Mongol",
    440:   "Japan",
    901:   "WWTac1",
    902:   "WWTac2",
    911:   "TAC911",
    999:   "WI",
    1776:  "USA",
    2404:  "SM4",
    2600:  "TG2600",
    3100:  "USABrg",
    3104:  "AZ",
    3106:  "CA",
    3111:  "DC",
    3112:  "FL",
    3113:  "GA",
    3117:  "IL",
    3118:  "IN",
    3119:  "IA",
    3121:  "KY",
    3124:  "MD",
    3125:  "MA",
    3126:  "MI",
    3127:  "MN",
    3129:  "MO",
    3137:  "NC",
    3139:  "OH",
    3140:  "OK",
    3142:  "PA",
    3146:  "SD",
    3147:  "TN",
    3148:  "TX",
    3151:  "VA",
    3153:  "WA",
    3155:  "WI",
    3166:  "DVSwit",
    3167:  "Allstr",
    3169:  "MidWst",
    3172:  "NERegn",
    3173:  "MidAtl",
    3174:  "SERegn",
    3175:  "SPlns",
    3176:  "SWRegn",
    3177:  "Mtn",
    3181:  "POTA",
    3199:  "Hurrnt",
    4000:  "Disc",
    5000:  "Stat",
    5555:  "TG5555",
    6666:  "TG6666",
    7777:  "Stroke",
    8001:  "TG8001",
    8205:  "TG8205",
    8790:  "P25",
    8888:  "TG8888",
    8951:  "TAC1",
    9480:  "ICQ",
    9911:  "EmcmUS",
    9912:  "EmCom",
    9990:  "Parrot",   # BM Parrot — Private Call only
    9998:  "Parrot",   # Legacy parrot alias — same function as 9990
    9999:  "TG9999",
    9101:  "Maritm",
    9102:  "Aviatn",
    9112:  "EmCom",
    27000: "Deact",
    31000: "EmComm",
    31014: "T31014",
    31122: "T31122",
    31171: "ILLink",
    31172: "ChiNet",
    31173: "NILEcm",
    31175: "Astro",
    31176: "ChiMet",
    31180: "INTac",
    31181: "INLink",
    31183: "INWxOp",
    31264: "MITac",
    31268: "UPTG",
    31292: "STLMet",
    31488: "T31488",
    31550: "WITac",
    31551: "WIFus",
    31555: "T31555",
    31665: "Campfr",
    46600: "T46600",
    48778: "T48778",
    63951: "T63951",
    310997: "Parrot",   # US regional Parrot (MCC 310 + 997) — Private Call only
}


# Readable short forms for names that would otherwise be cut badly ("Northeast" to "Northea").
_OWN_SHORT = [("northeast", "NEast"), ("north america", "NAmer"), ("audio watch", "AudioW"),
              ("world wide", "World"), ("worldwide", "World")]


def _clean(description: str) -> str:
    """The description without notes: "Region 1 / QSO 1 (PTT on demand)" gives "Region 1"."""
    text = re.sub(r"\(.*?\)|\*", " ", description)
    return re.split(r"\s+[/\-\u2013\u2014]\s+", text)[0].strip()


def _state_code(text: str) -> str:
    """ "NH" for "New Hampshire" or "New Hampshire Statewide"; "" when it doesn't start with a state."""
    from .builder import _STATE_ABBREV  # builder imports this module
    low = " ".join(text.lower().split())
    for name in sorted(_STATE_ABBREV, key=len, reverse=True):  # "West Virginia" before "Virginia"
        if low == name.lower() or low.startswith(name.lower() + " "):
            return _STATE_ABBREV[name]
    return ""


def _numbered(text: str) -> str:
    """
    A word that has a small number or a letter after it keeps it: "Region 1" gives "Region1",
    "JOTA Tac 2" "JOTA2", "XRF088 B" "XRF088B".
    """
    words = re.findall(r"[A-Za-z0-9]+", text)
    if len(words) == 2 and len(words[1]) == 1 and words[1].isupper():  # "XRF088 A" gives "XRF088A"
        return words[0][:6] + words[1]
    if len(words) < 2 or not words[0].isalpha() or (words[0].isupper() and len(words[0]) <= 3):
        return ""  # "CT Statewide 2" stays "CT"
    number = next((w for w in words[1:] if w.isdigit() and len(w) <= 2), "")
    return words[0][:7 - len(number)] + number if number else ""


def _own_abbrev(description: str) -> str:
    """
    A short name from a network's own description: "New England (Mon. 8 PM Net)" gives "NewEng",
    "World Wide" gives "World", "MA SW" gives "MA", "SKYWARN" gives "SKYWARN". At most 7 characters.
    """
    plain = " ".join(re.findall(r"[a-z0-9]+", re.sub(r"\(.*?\)|\*", " ", description.lower())))
    if tac := re.match(r"ne ?tac ?(\d)", plain):  # NEDECN writes "NETAC1", "NETAC 1" and "NE TAC1"
        return "NETAC" + tac.group(1)
    for start, short in _OWN_SHORT:
        if plain.startswith(start):
            return short
    clean = _clean(description)
    if short := _state_code(clean) or _numbered(clean):
        return short
    words = re.findall(r"[A-Za-z0-9]+", clean)
    if not words:
        return ""
    first = words[0]
    if len(first) <= 3 and not first.isupper() and len(words) > 1:  # "New England", not "MA SW"
        return (first + words[1])[:6]
    return first[:7]


def tg_abbrev(tg_id: int, description: str = "", own_name: bool = False) -> str:
    """
    Return a ≤7-char abbreviation for a talkgroup ID. The table is BrandMeister's numbering;
    own_name puts the network's own description first, for networks that number differently.
    """
    if own_name and description and (own := _own_abbrev(description)):
        return own
    if tg_id in TG_ABBREV:
        return TG_ABBREV[tg_id]
    if description:
        clean = _clean(description)
        # US talkgroups (31xx) named after a state take its code; "Georgia" 282 is the country
        if (str(tg_id).startswith("31") and (state := _state_code(clean))) or (state := _numbered(clean)):
            return state
        # Otherwise the first word of the description, cleaned of non-alphanum chars
        word = re.sub(r"[^A-Za-z0-9]", "", clean.split()[0]) if clean.split() else ""
        if word:
            return word[:6]
    return str(tg_id)  # the whole number: cut short, 312525 would read as 31252


# ---------------------------------------------------------------------------
# Talkgroups that require Private Call type instead of Group Call.
#
# BrandMeister Parrot works ONLY as a Private Call — as a Group Call it is
# silently ignored.  Verified IDs:
#   9990   — Primary BM Parrot (worldwide)
#   310997 — US regional Parrot (MCC 310 + 997)
#   9998   — Legacy alias; kept for compatibility but 9990/310997 are preferred
# ---------------------------------------------------------------------------
PRIVATE_CALL_TGS: set[int] = {9990, 9998, 310997}


# ---------------------------------------------------------------------------
# Networks. RadioID keeps them as typed: "BM, DMR-MARC, M17", "Brandmister", "NEDECN".
# ---------------------------------------------------------------------------
_BRANDMEISTER = r"\bbran?d?\s*[mn][aeiy]|\bBM\b"   # also "branmister", "BrandNeister", "Brandmaster"
_MARC = r"marc"                                         # "DMR-MARC", "DMRMARC", "DMR MARC"

# Prefix on talkgroup and zone names, in the order tried; the network named first wins.
NETWORK_LABELS: list[tuple[str, str]] = [
    ("BM", _BRANDMEISTER),
    ("DM", _MARC),
    ("NE", r"ne[dc]ecn"),                # NEDECN, and the typo "NECECN"
    ("CA", r"\bct[\s-]*ares"),           # CT-ARES
    ("BX", r"bronx"),                    # Bronx-TRBO in all its spellings
    ("NY", r"\bny[\s-]*dmr\b"),          # NY-DMR
]

# Which talkgroup numbering a network follows, for its default talkgroups.
_STYLE_BY_NAME = {"chicagoland-cc": "BM", "tristate": "MARC"}


def network_prefix(network: str) -> str:
    """The short label for a network on talkgroup and zone names: BM, DM, NE, CA, BX, NY, or DMR."""
    found = [(m.start(), label) for label, pattern in NETWORK_LABELS
             if (m := re.search(pattern, network or "", re.I))]
    return min(found)[1] if found else "DMR"


def network_style(network: str) -> str:
    """
    "BM" or "MARC" for networks that use BrandMeister's or DMR-MARC's talkgroup numbering, else "".
    BrandMeister's talkgroup names, parrot and disconnect apply only to those.
    """
    if not network:
        return "BM"  # the CLI's default network
    if style := _STYLE_BY_NAME.get(network.strip().lower()):
        return style
    label = network_prefix(network)
    return {"BM": "BM", "DM": "MARC"}.get(label, "")


# RadioID ipsc_network spellings are self-reported and wildly inconsistent.
# Each key is the canonical UI label; the list covers all observed variants.
NETWORK_ALIASES: dict[str, list[str]] = {
    "BrandMeister": ["BrandMeister", "Brandmeister", "BRANDMEISTER", "BM", "bm", "Bm",
                     "BrandMesiter", "Brandmister"],
    "DMR-MARC":     ["DMR-MARC", "MARC",
                     "ChicagoLand-CC", "Chicagoland-CC", "ChicagoLand-CC ",
                     "ChicagoLand", "Chicagoland", "Chicago Land", "chicago land cc ",
                     "Chicagoland C-Bridge", "chi-dmr", "DMR-IL"],
    "Tristate":     ["Tristate", "TriState", "TriStateDMR", "TriSTateDMR"],
    "ChicagoLand-CC": [],  # folded into DMR-MARC above; kept for UI/CLI compat
}


def network_groups(network: str) -> set[str]:
    """Which of the page's network choices a free-text network name belongs to."""
    groups = set()
    if re.search(_BRANDMEISTER, network, re.I):
        groups.add("BrandMeister")
    if re.search(_MARC, network, re.I):
        groups.add("DMR-MARC")
    if re.search(r"tri-?state", network, re.I):
        groups.add("Tristate")
    if re.search(r"chicago|chi-dmr|DMR-IL", network, re.I):
        groups.add("ChicagoLand-CC")
    return groups or {"Other"}  # includes repeaters with no network listed


def expand_networks(selected: list[str]) -> list[str]:
    """Expand UI/CLI network names to all RadioID ipsc_network variants."""
    out: list[str] = []
    for n in selected:
        out.extend(NETWORK_ALIASES.get(n, [n]))
    return out



# ---------------------------------------------------------------------------
# Fallback TG lists used when RadioID has no talkgroups for a repeater
# ---------------------------------------------------------------------------

# Standard Brandmeister minimal loadout (TS1 wide-area, TS2 local/tactical)
BM_DEFAULTS: list[Talkgroup] = [
    Talkgroup(id=91,   timeslot=1, description="Worldwide"),
    Talkgroup(id=93,   timeslot=1, description="North America"),
    Talkgroup(id=3117, timeslot=1, description="Illinois"),
    Talkgroup(id=3118, timeslot=1, description="Indiana"),
    Talkgroup(id=9,    timeslot=2, description="Local"),
    Talkgroup(id=310,  timeslot=2, description="TAC 310"),
    Talkgroup(id=311,  timeslot=2, description="TAC 311"),
    Talkgroup(id=312,  timeslot=2, description="TAC 312"),
]

# DMR-MARC standard loadout (Tristate/MARC networks follow same TG plan)
MARC_DEFAULTS: list[Talkgroup] = [
    Talkgroup(id=8,    timeslot=1, description="TriState"),
    Talkgroup(id=1,    timeslot=2, description="Worldwide"),
    Talkgroup(id=3,    timeslot=2, description="North America"),
    Talkgroup(id=9,    timeslot=2, description="Talk"),
    Talkgroup(id=13,   timeslot=2, description="WW English"),
    Talkgroup(id=4000, timeslot=2, description="Disconnect"),
    Talkgroup(id=5000, timeslot=2, description="Status"),
]

# Simple Brandmeister-only repeater (minimal — WW/NA + local/TAC)
BM_SIMPLE_DEFAULTS: list[Talkgroup] = [
    Talkgroup(id=91,  timeslot=1, description="Worldwide"),
    Talkgroup(id=93,  timeslot=1, description="North America"),
    Talkgroup(id=9,   timeslot=2, description="Local"),
    Talkgroup(id=310, timeslot=2, description="TAC 310"),
    Talkgroup(id=312, timeslot=2, description="TAC 312"),
]

NETWORK_DEFAULTS: dict[str, list[Talkgroup]] = {
    "BM":   BM_DEFAULTS,
    "MARC": MARC_DEFAULTS,
}


def defaults_for_network(network: str) -> list[Talkgroup]:
    return NETWORK_DEFAULTS.get(network_style(network), BM_SIMPLE_DEFAULTS)


# ---------------------------------------------------------------------------
# Brandmeister hotspot TG catalog — common/useful TGs a user might want
# Grouped for display in the web UI
# ---------------------------------------------------------------------------

BM_HOTSPOT_TGS: list[dict] = [
    # --- Wide area ---
    {"id": 91,    "name": "Worldwide",        "group": "Wide Area"},
    {"id": 93,    "name": "North America",    "group": "Wide Area"},
    {"id": 1776,  "name": "USA 1776",         "group": "Wide Area"},
    {"id": 3100,  "name": "USA Bridge",       "group": "Wide Area"},
    # --- US regions ---
    {"id": 3172,  "name": "Northeast",        "group": "US Regions"},
    {"id": 3173,  "name": "Mid-Atlantic",     "group": "US Regions"},
    {"id": 3174,  "name": "Southeast",        "group": "US Regions"},
    {"id": 3169,  "name": "Midwest",          "group": "US Regions"},
    {"id": 3175,  "name": "South Plains",     "group": "US Regions"},
    {"id": 3176,  "name": "Southwest",        "group": "US Regions"},
    {"id": 3177,  "name": "Mountain",         "group": "US Regions"},
    # --- US states ---
    {"id": 3104,  "name": "Arizona",          "group": "US States"},
    {"id": 3106,  "name": "California",       "group": "US States"},
    {"id": 3111,  "name": "DC",               "group": "US States"},
    {"id": 3112,  "name": "Florida",          "group": "US States"},
    {"id": 3113,  "name": "Georgia",          "group": "US States"},
    {"id": 3117,  "name": "Illinois",         "group": "US States"},
    {"id": 3118,  "name": "Indiana",          "group": "US States"},
    {"id": 3119,  "name": "Iowa",             "group": "US States"},
    {"id": 3121,  "name": "Kentucky",         "group": "US States"},
    {"id": 3124,  "name": "Maryland",         "group": "US States"},
    {"id": 3125,  "name": "Massachusetts",    "group": "US States"},
    {"id": 3126,  "name": "Michigan",         "group": "US States"},
    {"id": 3127,  "name": "Minnesota",        "group": "US States"},
    {"id": 3129,  "name": "Missouri",         "group": "US States"},
    {"id": 3137,  "name": "North Carolina",   "group": "US States"},
    {"id": 3139,  "name": "Ohio",             "group": "US States"},
    {"id": 3140,  "name": "Oklahoma",         "group": "US States"},
    {"id": 3142,  "name": "Pennsylvania",     "group": "US States"},
    {"id": 3146,  "name": "South Dakota",     "group": "US States"},
    {"id": 3147,  "name": "Tennessee",        "group": "US States"},
    {"id": 3148,  "name": "Texas",            "group": "US States"},
    {"id": 3151,  "name": "Virginia",         "group": "US States"},
    {"id": 3153,  "name": "Washington",       "group": "US States"},
    {"id": 3155,  "name": "Wisconsin",        "group": "US States"},
    # --- Local/Illinois area ---
    {"id": 31171, "name": "IL Link",          "group": "IL/Midwest"},
    {"id": 31172, "name": "Chicago Net",      "group": "IL/Midwest"},
    {"id": 31173, "name": "N IL EmComm",      "group": "IL/Midwest"},
    {"id": 31176, "name": "Chicago Metro",    "group": "IL/Midwest"},
    {"id": 31268, "name": "Upper MI",         "group": "IL/Midwest"},
    {"id": 31292, "name": "STL Metro",        "group": "IL/Midwest"},
    {"id": 31551, "name": "WI Fusion",        "group": "IL/Midwest"},
    {"id": 31665, "name": "Campfire",         "group": "IL/Midwest"},
    # --- TAC ---
    {"id": 310,   "name": "TAC 310",          "group": "TAC"},
    {"id": 311,   "name": "TAC 311",          "group": "TAC"},
    {"id": 312,   "name": "TAC 312",          "group": "TAC"},
    {"id": 313,   "name": "TAC 313",          "group": "TAC"},
    {"id": 317,   "name": "TAC 317",          "group": "TAC"},
    # --- Activity/utility ---
    {"id": 3167,  "name": "Allstar",          "group": "Activity"},
    {"id": 3166,  "name": "DVSwitch",         "group": "Activity"},
    {"id": 3181,  "name": "POTA",             "group": "Activity"},
    {"id": 3199,  "name": "Hurricane Net",    "group": "Activity"},
    {"id": 31000, "name": "EmComm",           "group": "Activity"},
    {"id": 9990,   "name": "Parrot (Private Call)",    "group": "Activity"},
    {"id": 310997, "name": "Parrot US (Private Call)", "group": "Activity"},
    {"id": 27000, "name": "Deactivate TG",    "group": "Activity"},
    # --- Local/simplex ---
    {"id": 9,     "name": "Local",            "group": "Local"},
    {"id": 1,     "name": "Local (alt)",      "group": "Local"},
]
