"""
CodePlugger Modified Web UI — FastAPI backend

Serves the single-page UI and provides API endpoints for:
  - DMR ID lookup
  - Repeater search
  - Hotspot talkgroup catalog
  - Codeplug generation (ZIP download)
"""

import os
import sys
from pathlib import Path

# Ensure the project root is on the path so we can import codeplug/
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Resolve static dir — works in both dev and PyInstaller frozen builds
from codeplug.paths import ROOT as _PKG_ROOT

import functools
import json
import re
import sqlite3
import threading
import time
import traceback
from datetime import datetime

import httpx
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse, FileResponse
from urllib.parse import urlsplit
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, field_validator, model_validator
from typing import Dict, List, Literal, Optional

from codeplug import radioid, csv_export, brandmeister
from codeplug import auth, continents, dmr_networks, dvref, fetchers, history, keys, mygmrs, wpsd, nedecn, places, radiofoundry, radioreference, repeater_db, user_files, user_lists, users
from codeplug import bm_talkgroups as bm_catalog_mod
from codeplug.builder import (_STATE_ABBREV, ZONE_NAME_LEN, CodeplugBuilder, callsign_name, freq_start, hotspot_slot, make_hotspot_contact_name,
                              make_hotspot_full_name, town_name)
from codeplug.defaults import network_groups
from codeplug.models import Channel, CodeplugRequest, Contact, Repeater, Talkgroup, Zone

app = FastAPI(title="CodePlugger Modified")


# Open to someone not signed in: the sign-in page and what it needs.
_PUBLIC = ("/", "/api/health", "/api/auth/status", "/api/auth/login", "/api/auth/setup", "/api/auth/logout",
           "/api/auth/proxy-status")


def _header(scope, name: bytes) -> str:
    return next((v.decode("latin-1") for k, v in scope.get("headers", []) if k == name), "")


class _AccountMiddleware:
    """
    Note whose request this is, so settings and keys come from that account. With sign-in on, only the
    sign-in page is open to someone not signed in. A change sent from another website's page is refused.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        origin = _header(scope, b"origin")
        if scope["method"] not in ("GET", "HEAD", "OPTIONS") and origin and \
                urlsplit(origin).netloc.lower() != _header(scope, b"host").lower():
            return await JSONResponse({"detail": "Changes must come from this app's own page."}, 403)(scope, receive, send)
        uid = await run_in_threadpool(users.for_request, scope)
        path = scope["path"]
        if uid == users.ANONYMOUS and not (path in _PUBLIC or path.startswith("/static/")):
            return await JSONResponse({"detail": "Sign in first."}, 401)(scope, receive, send)
        token = users.current.set(uid)
        try:
            await self.app(scope, receive, send)
        finally:
            users.current.reset(token)


app.add_middleware(_AccountMiddleware)


_SITE_NAMES = {"radioid.net": "RadioID", "repeaterbook.com": "RepeaterBook", "brandmeister.network": "BrandMeister",
               "dvref.com": "DVRef", "tgif.network": "TGIF", "freestar.network": "FreeSTAR", "dstarinfo.com": "DSTARInfo",
               "docs.google.com": "NEDECN's sheet", "wpsd.direct": "The hotspot", "radioreference.com": "RadioReference"}


def _site_of(error: httpx.HTTPError) -> str:
    """The name of the site a failed request went to, by its host."""
    try:
        host = error.request.url.host
    except RuntimeError:
        return "A site"
    return next((name for domain, name in _SITE_NAMES.items() if host == domain or host.endswith("." + domain)), host)


@app.exception_handler(httpx.HTTPError)
def site_failed(request: Request, error: httpx.HTTPError):
    """A site request no handler caught: say which site, which request and why."""
    print(f"[{request.url.path}] {fetchers.explain(_site_of(error), error)}")
    return JSONResponse(status_code=502, content={"detail": fetchers.explain(_site_of(error), error)})


def _field(loc) -> str:
    """A pydantic error location as words: ("body", "locations", 0, "state") -> "locations 1 state"."""
    parts = [str(p + 1) if isinstance(p, int) else str(p).replace("_", " ") for p in loc if p not in ("body", "query")]
    return " ".join(parts) or "the request"


@app.exception_handler(RequestValidationError)
def request_refused(request: Request, error: RequestValidationError):
    """A request the page sent with a field this app won't take: name each field and what's wrong with it."""
    problems = [f"{_field(e.get('loc', ()))}: {e.get('msg', 'not accepted')}" for e in error.errors()[:8]]
    more = len(error.errors()) - len(problems)
    detail = "Not accepted. " + "; ".join(problems) + (f"; and {more} more" if more > 0 else "") + "."
    print(f"[{request.url.path}] {detail}")
    return JSONResponse(status_code=422, content={"detail": detail})


@app.exception_handler(Exception)
def server_failed(request: Request, error: Exception):
    """Anything else that went wrong: named, and its traceback in the server's log for fixing."""
    traceback.print_exception(error)
    return JSONResponse(status_code=500, content={
        "detail": f"Something went wrong on the server while handling {request.url.path} ({type(error).__name__}). "
                  "The details are in the server's log; please report it."})


def _from_brandmeister(call, *args, problems: list | None = None, skipped: str = ""):
    """
    BrandMeister only adds detail, so a bad key or an outage must not stop the rest. What failed, and what was
    `skipped` because of it, is added to `problems` for the user.
    """
    try:
        return call(*args)
    except (httpx.HTTPError, ValueError, AttributeError, TypeError) as e:
        text = fetchers.explain("BrandMeister", e) + (f" {skipped}" if skipped else "")
        print(f"[brandmeister] {text}")
        if problems is not None:
            problems.append(text)
        return {}


# Serve static files (the single-page UI)
STATIC_DIR = _PKG_ROOT / "web" / "static"
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------

SELECTIONS_MAX = 256 * 1024  # bytes of saved page selections per account


class Settings(BaseModel):
    """What the page remembers. A missing field is left as it is."""
    dmr_id: Optional[int] = Field(default=None, ge=1, lt=2 ** 24)
    nxdn_id: Optional[int] = Field(default=None, ge=0, le=65519)  # 0: none
    states: Optional[List[str]] = Field(default=None, max_length=len(_STATE_ABBREV))
    origin: Optional[str] = Field(default=None, max_length=80)
    max_miles: Optional[int] = Field(default=None, ge=0, le=3000)
    hide_unknown: Optional[bool] = None
    name_length: Optional[int] = Field(default=None, ge=8, le=16)
    firmware: Optional[Literal["factory", "wavex", "radiofoundry"]] = None  # which programming software the export is for
    keep_copy: Optional[bool] = None  # keep each generated codeplug in My files
    wpsd_url: Optional[str] = Field(default=None, max_length=200)  # the user's WPSD hotspot (codeplug/wpsd.py)
    # Everything picked on the page (networks, repeaters, talkgroups, reflectors, options), restored on the next
    # visit. The page's own shape; the server only keeps it, within a size limit.
    selections: Optional[dict] = None

    @field_validator("selections")
    @classmethod
    def small_selections(cls, v):
        if v is not None and len(json.dumps(v)) > SELECTIONS_MAX:
            raise ValueError(f"selections are larger than {SELECTIONS_MAX // 1024} KB")
        return v

    @field_validator("states")
    @classmethod
    def known_states(cls, states):
        if states is not None and not set(states) <= set(_STATE_ABBREV):
            raise ValueError("unknown state")
        return list(dict.fromkeys(states)) if states is not None else None


class LookupUserRequest(BaseModel):
    """Any one is enough: a DMR ID is looked up first, then an NXDN ID, then the call sign."""
    dmr_id: Optional[int] = Field(default=None, ge=1, lt=2 ** 24)
    nxdn_id: Optional[int] = Field(default=None, ge=1, le=65519)
    callsign: Optional[str] = Field(default=None, max_length=12, pattern=r"^\s*[A-Za-z0-9/]{3,12}\s*$")


class LookupUserResponse(BaseModel):
    dmr_id: int            # 0: none found
    callsign: str
    name: str
    city: str
    state: str
    nxdn_id: int = 0       # 0: none found (or not looked up)
    dmr_ids: List[int] = []   # every DMR ID RadioID lists for the call sign, when it was searched
    nxdn_ids: List[int] = []
    notes: List[str] = []


class Location(BaseModel):
    city: str
    state: str


class DistanceLimit(BaseModel):
    origin: str = Field(default="", max_length=80)  # "Town, State" or a grid square; empty means no distances
    max_miles: int = Field(default=0, ge=0, le=3000)  # 0 means no limit
    hide_unknown: bool = False  # with a limit, also leave out repeaters that cannot be placed


class SearchRepeatersRequest(DistanceLimit):
    locations: List[Location]
    networks: List[str] = []  # groups from defaults.network_groups; empty means every network


class RepeaterInfo(BaseModel):
    key: str  # sent back in selected_repeaters
    callsign: str
    city: str
    state: str
    rx_freq: float
    tx_freq: float
    color_code: int
    network: str
    timeslot_summary: str
    bm_verified: bool
    talkgroup_count: int
    selected: bool = True
    also_fm: bool = False  # the same callsign and frequency is in the analog list
    distance_miles: Optional[float] = None  # None: no location given, or the town is unknown
    same_channel: List[str] = []  # other listings in the town on this frequency and color code
    nedecn: str = ""  # "listed" or "not listed" on NEDECN's own repeater list; "" when it does not apply
    listed_by: str = ""  # "RepeaterBook", "RepeaterBook + RadioID" or "BrandMeister"; "": RadioID (or NEDECN) alone
    tg_source: str = ""  # where the talkgroups shown came from: "BrandMeister", "NEDECN", "RadioID"; "": none
    bm_later: bool = False  # on BrandMeister: its own talkgroups are read when the codeplug is made


class SearchRepeatersResponse(BaseModel):
    repeaters: List[RepeaterInfo]
    missing_states: List[str] = []  # nothing saved for these yet
    out_of_band: int = 0  # left out: a frequency is outside the 2m and 70cm ham bands


class ManualTG(BaseModel):
    name: str    # display name, cut to the request's name_length
    tg_id: int


class RepeaterDetails(BaseModel):
    """What RepeaterBook lists for a repeater beyond its channel (user_lists.repeaterbook_details); shown and exported."""
    rx_tone:     str = Field(default="", max_length=8)       # the tone it sends: for tone squelch, when chosen
    use:         str = Field(default="", max_length=12)      # OPEN, CLOSED, PRIVATE
    landmark:    str = Field(default="", max_length=300)
    notes:       str = Field(default="", max_length=300)
    last_update: str = Field(default="", max_length=40)
    rb_id:       str = Field(default="", max_length=12)
    rb_state_id: str = Field(default="", max_length=4)
    emcomm:      List[str] = Field(default=[], max_length=8)
    nodes:       Dict[str, str] = Field(default={}, max_length=8)


def _repeater_details(saved: dict | None) -> RepeaterDetails:
    """A stored details dict as the model, cut to its limits; {} when it doesn't fit."""
    s = saved or {}
    try:
        return RepeaterDetails(
            **{k: str(s.get(k) or "")[:n] for k, n in (("rx_tone", 8), ("use", 12), ("landmark", 300), ("notes", 300),
                                                       ("last_update", 40), ("rb_id", 12), ("rb_state_id", 4))},
            emcomm=[str(x)[:20] for x in (s.get("emcomm") or [])][:8],
            nodes={str(k)[:12]: str(v)[:12] for k, v in list((s.get("nodes") or {}).items())[:8]})
    except ValueError:
        return RepeaterDetails()


def _details_line(callsign: str, rx: float, town: str, state: str, d: RepeaterDetails, mode: str = "") -> str:
    """One repeater in the README's REPEATER DETAILS section."""
    parts = [x for x in (
        d.landmark and f"at {d.landmark}", d.use and d.use.title(),
        d.rx_tone and f"sends tone {d.rx_tone}", ", ".join(d.emcomm),
        ", ".join(f"{k} {v}" for k, v in d.nodes.items()), d.last_update and f"listing updated {d.last_update}") if x]
    head = f"- {callsign} {mode + ' ' if mode else ''}{rx:.4f} {town}{', ' + state if state else ''}".rstrip()
    lines = [head + (": " + "; ".join(parts) if parts else "")]
    if d.notes:
        lines.append(f"    Notes: {d.notes}")
    if link := user_lists.repeaterbook_link(d.model_dump()):
        lines.append(f"    {link}")
    return "\n".join(lines)


class AnalogRepeaterInfo(BaseModel):
    name:         str
    callsign:     str
    rx_freq:      float
    tx_freq:      float
    ctcss_encode: str
    county_name:  str
    state:        str = ""
    selected:     bool = True
    from_repeaterbook: bool = False  # must be credited wherever it is shown or exported
    also_dmr: bool = False  # the same callsign and frequency is in the DMR list
    distance_miles: Optional[float] = None
    same_channel: List[str] = []  # other listings in the state the radio can't tell apart: same frequencies and tone
    details: RepeaterDetails = RepeaterDetails()
    link: str = ""  # its RepeaterBook page
    custom: bool = False   # one the user added by hand
    rx_tone: str = "None"  # a custom one's receive tone (tone squelch), which the codeplug always uses
    listed_by: str = ""    # "RadioReference": from the user's own RadioReference download, no other list has it


class SearchAnalogRequest(DistanceLimit):
    locations: List[Location]


class AnalogRepeaterInput(BaseModel):
    name:         str
    callsign:     str
    rx_freq:      float
    tx_freq:      float
    ctcss_encode: str
    state:        str = ""
    from_repeaterbook: bool = False
    town:         str = ""  # sent by the page: the codeplug then names the channel at the chosen length
    ctcss_decode: str = Field(default="None", pattern=r"^(None|\d{2,3}\.\d|D\d{3}[NI])$")  # tone squelch, when chosen
    details:      RepeaterDetails = RepeaterDetails()


class DigitalRepeaterInput(BaseModel):
    """One of RepeaterBook's P25, NXDN, YSF, D-STAR or M17 repeaters, as /api/search-digital listed it."""
    mode: Literal["P25", "NXDN", "YSF", "DSTAR", "M17"]
    callsign: str = Field(max_length=12)
    city: str = Field(default="", max_length=60)
    state: str = Field(default="", max_length=40)
    rx_freq: float = Field(gt=0, lt=2000)
    tx_freq: float = Field(gt=0, lt=2000)
    settings: Dict[str, Optional[str]] = Field(default={})   # nac, ran, dgid_up, dgid_down, dsc, can
    details: RepeaterDetails = RepeaterDetails()
    name: str = Field(default="", max_length=40)   # one of your own: the name you gave it


_TONE = r"^(None|\d{2,3}\.\d|D\d{3}[NI])$"


class GmrsInfo(BaseModel):
    """One of the account's GMRS repeaters (its myGMRS exports), as /api/search-gmrs lists it."""
    key: str
    name: str
    state: str
    rx_freq: float
    tx_freq: float
    rx_tone: str
    tx_tone: str
    rx_tone_text: str = ""
    tx_tone_text: str = ""
    status: str = ""
    access: str = ""
    updated: str = ""
    notes: str = ""
    link: str = ""
    distance_miles: Optional[float] = None


class GmrsInput(BaseModel):
    """A ticked GMRS repeater: a full channel (both tones), in the GMRS zones."""
    name: str = Field(min_length=1, max_length=80)
    state: str = Field(default="", max_length=40)
    rx_freq: float = Field(ge=462.5, le=462.75)
    tx_freq: float = Field(ge=467.5, le=467.75)
    rx_tone: str = Field(default="None", pattern=_TONE)
    tx_tone: str = Field(default="None", pattern=_TONE)
    access: str = Field(default="", max_length=60)
    status: str = Field(default="", max_length=40)
    updated: str = Field(default="", max_length=20)
    notes: str = Field(default="", max_length=mygmrs.NOTES_MAX)
    link: str = Field(default="", max_length=80, pattern=r"^(https://mygmrs\.com/repeater/\d+)?$")


class RRLogin(BaseModel):
    username: str = Field(default="", max_length=100)
    password: str = Field(default="", max_length=200, repr=False)
    states: List[str] = Field(default=[], max_length=fetchers.MAX_STATES)


class ScannerInfo(BaseModel):
    """One of the account's RadioReference frequencies, as /api/search-scanner lists it."""
    key: str
    county: str
    state: str
    source: str
    category: str
    subcategory: str
    kind: str
    rx_freq: float
    input: Optional[float] = None
    mode: str
    tone: str = ""
    nac: str = ""
    ran: Optional[int] = None
    tone_text: str = ""
    alpha: str = ""
    descr: str = ""
    tags: str = ""
    enc: int = 0
    color_code: str = ""
    tg: str = ""
    slot: str = ""
    system: str = ""
    updated: str = ""
    sid: Optional[int] = None   # a trunked system's id
    tg_count: int = 0           # its talkgroups the radio can hear (encrypted ones left out)
    distance_miles: Optional[float] = None


class ScannerInput(BaseModel):
    """A ticked RadioReference frequency: a receive-only channel."""
    county: str = Field(default="", max_length=80)
    state: str = Field(default="", max_length=40)
    source: str = Field(default="", max_length=80)
    category: str = Field(default="", max_length=80)
    subcategory: str = Field(default="", max_length=80)
    kind: Literal["conv", "trunk"] = "conv"
    rx_freq: float = Field(ge=108.0, le=480.0)
    mode: Literal["FM", "FMN", "AM", "DMR", "P25", "NXDN"]
    tone: str = Field(default="", pattern=r"^(|\d{2,3}\.\d|D\d{3}[NI])$")
    nac: str = Field(default="", pattern=r"^[0-9A-Fa-f]{0,3}$")
    ran: Optional[int] = Field(default=None, ge=0, le=63)
    alpha: str = Field(default="", max_length=40)
    descr: str = Field(default="", max_length=160)
    tags: str = Field(default="", max_length=160)
    color_code: str = Field(default="", max_length=4)
    tg: str = Field(default="", max_length=10)
    slot: str = Field(default="", max_length=4)
    system: str = Field(default="", max_length=60)
    sid: Optional[int] = Field(default=None, ge=1)


class GenerateRequest(BaseModel):
    dmr_id: int
    nxdn_id: int = Field(0, ge=0, le=65519)   # 0: none; for WaveX (when the project has none) and RadioFoundry
    callsign: str
    city: str
    state: str
    locations: List[Location]
    networks: List[str]
    selected_repeaters: List[str]  # RepeaterInfo.key values to include
    hotspot_tg_ids: List[int]
    manual_hotspot_tgs: List[ManualTG] = []
    # A duplex hotspot's slot for each talkgroup, read from WPSD: "bm:93" -> 1 ("tgif:…", "systemx:…" for those zones).
    # Simplex hotspots use slot 2 whatever this says.
    hotspot_slots: Dict[str, int] = {}
    selected_analog: List[AnalogRepeaterInput] = []
    # WaveX: RepeaterBook's P25, NXDN, YSF, D-STAR and M17 repeaters ticked in step 5, a zone per state and mode
    selected_digital: List[DigitalRepeaterInput] = Field(default=[], max_length=2000)
    # GMRS repeaters from the user's myGMRS exports, in "GMRS" zones. They need gmrs_listen_only: the page's warning
    # that the radio isn't certified for GMRS, so the channels are for listening, confirmed by the user
    selected_gmrs: List[GmrsInput] = Field(default=[], max_length=1000)
    gmrs_simplex: bool = False   # the 30 standard GMRS channels (22 simplex + 8 repeater), zone "GMRS Channels" (one tick box on the page)
    gmrs_listen_only: bool = False
    # RadioReference frequencies, receive-only channels. They need scanner_listen_only: the page's own warning.
    selected_scanner: List[ScannerInput] = Field(default=[], max_length=4000)
    scanner_listen_only: bool = False
    hotspot_freq: float = Field(default=433.550, gt=0)      # the hotspot's output: the radio listens here
    hotspot_tx_freq: float = Field(default=0.0, ge=0)       # a duplex hotspot's input, where the radio transmits; 0: simplex
    power: str = "High"
    country: str = "United States"
    initials: str = ""  # no longer asked for; old pages still send it
    name_length: int = Field(default=16, ge=8, le=16)  # ignored: generate sets the firmware's own (NAME_WIDTH)
    include_contacts: bool = False  # add saved contacts for these states
    contact_continents: List[str] = Field(default=[], max_length=6)  # and saved contacts on these continents
    export: Literal["both", "digital", "analog"] = "both"
    # factory: the files Baofeng's CPS imports. wavex: the files the WaveX CPS imports (custom firmware).
    # radiofoundry: a qdmr codeplug file for RadioFoundry's Codeplug Editor (open firmware)
    firmware: Literal["factory", "wavex", "radiofoundry"] = "factory"
    # WaveX: the project the user saved from their radio in the WaveX CPS (Backups > Save project).
    # The export puts the codeplug in it, so their call sign, DMR ID and settings stay as they are.
    wavex_project: Optional[dict] = None
    wavex_project_file: Optional[int] = None  # or one kept in My files
    wavex_add_dmr_contacts: bool = False  # and add the codeplug's talk groups to the radio's DMR contacts
    wavex_keep_zones: bool = True   # keep the project's zones the user made in the WaveX CPS (csv_export)
    # WaveX: reflectors ticked in the NXDN, P25, YSF, M17 and D-STAR tabs, by their number (D-STAR: "REF001C");
    # each becomes a hotspot channel
    reflectors: Dict[Literal["nxdn", "p25", "ysf", "m17", "dstar"], List[str]] = Field(default={})
    # Hotspot talkgroups on other DMR networks, by their own number, and the digit the hotspot's dial plan puts in
    # front of each network's numbers (WPSD: 5 for TGIF, 4 for SystemX). None: dialled as they are.
    network_tgs: Dict[Literal["tgif", "systemx"], List[int]] = Field(default={})
    network_prefix: Dict[Literal["tgif", "systemx"], Optional[int]] = Field(default={})

    @field_validator("network_tgs")
    @classmethod
    def _few_network_tgs(cls, v):
        if sum(len(x) for x in v.values()) > 1000:
            raise ValueError("at most 1000 talkgroups on other networks")
        return {k: [n for n in dict.fromkeys(x) if 0 < n < 10 ** 8] for k, x in v.items()}

    @field_validator("network_prefix")
    @classmethod
    def _one_digit(cls, v):
        if any(p is not None and not 0 <= p <= 9 for p in v.values()):
            raise ValueError("a network prefix is one digit")
        return v

    @field_validator("reflectors")
    @classmethod
    def _few_reflectors(cls, v):
        if sum(len(x) for x in v.values()) > csv_export.WAVEX_CHANNELS:
            raise ValueError(f"at most {csv_export.WAVEX_CHANNELS} reflectors")
        return {k: [str(d)[:12] for d in x] for k, x in v.items()}
    keep_copy: bool = False  # also keep the ZIP in My files
    check_only: bool = False  # only say what wouldn't fit in the radio: nothing is downloaded, kept or recorded


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.get("/", response_class=HTMLResponse)
async def index():
    if users.user_id() == users.ANONYMOUS:
        return FileResponse(STATIC_DIR / "signin.html", headers={"Cache-Control": "no-store"})
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------------------
# Signing in (CODEPLUGGER_AUTH=local) and managing accounts
# ---------------------------------------------------------------------------

class SignIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=auth.MAX_PASSWORD)


class SetUp(SignIn):
    code: str = Field(min_length=1, max_length=40)


class NewPassword(BaseModel):
    current: str = Field(min_length=1, max_length=auth.MAX_PASSWORD)
    new: str = Field(min_length=1, max_length=auth.MAX_PASSWORD)


class NewAccount(SignIn):
    email: str = Field(default="", max_length=254)
    is_admin: bool = False


class AccountChange(BaseModel):
    is_admin: Optional[bool] = None
    disabled: Optional[bool] = None
    email: Optional[str] = Field(default=None, max_length=254)
    password: Optional[str] = Field(default=None, min_length=1, max_length=auth.MAX_PASSWORD)
    unlink: Optional[bool] = None


def _sign_in_on():
    if users.mode() == "none":
        raise HTTPException(status_code=409, detail="Sign-in is off. Set CODEPLUGGER_AUTH=local to use accounts.")


def _form_on():
    _sign_in_on()
    if not users.local_sign_in():
        raise HTTPException(status_code=409, detail="This app signs people in through Authentik, not with a password here.")


def _admin() -> int:
    _sign_in_on()
    uid = users.user_id()
    if not users.is_admin(uid):
        raise HTTPException(status_code=403, detail="Only an admin can manage accounts.")
    return uid


def _with_db(work):
    conn = repeater_db.get_connection()
    try:
        return work(conn)
    except users.AccountError as e:
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        conn.close()


def _start_session(request: Request, response: Response, uid: int) -> None:
    token = _with_db(lambda conn: auth.new_session(conn, uid))
    secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "").lower() == "https"
    response.set_cookie(auth.COOKIE, token, max_age=auth.SESSION_DAYS * 86400, httponly=True, samesite="lax",
                        secure=secure, path="/")


@app.get("/api/auth/status")
def auth_status():
    """How this app signs people in, and whether the first admin still has to be set up."""
    mode = users.mode()
    if mode == "none":
        return {"mode": mode, "signed_in": True, "needs_setup": False}
    setup = users.local_sign_in() and _with_db(users.needs_setup)
    if setup:
        auth.setup_code()  # printed to the server's log
    return {"mode": mode, "signed_in": users.user_id() != users.ANONYMOUS, "needs_setup": setup}


@app.get("/api/auth/proxy-status")
def proxy_status(request: Request):
    """For the sign-in page: whether Authentik signed someone in who may not use this app."""
    person = users.proxy_user(request.scope) if users.mode().startswith("proxy") else None
    return {"authentik_user": person.username if person and users.user_id() == users.ANONYMOUS else ""}


@app.put("/api/auth/setup")
def set_up(req: SetUp, request: Request, response: Response):
    _form_on()
    if not auth.check_setup_code(req.code):
        raise HTTPException(status_code=403, detail="That setup code is not right. It is in the server's log.")
    uid = _with_db(lambda conn: users.set_up_first_admin(conn, req.username.strip(), req.password))
    auth.forget_setup_code()
    _start_session(request, response, uid)
    return {"ok": True}


@app.put("/api/auth/login")
def log_in(req: SignIn, request: Request, response: Response):
    _form_on()
    name, address = req.username.strip(), request.client.host if request.client else ""
    if wait := auth.blocked_for(name, address):
        raise HTTPException(status_code=429, detail=f"Too many failed sign-ins. Try again in {max(1, round(wait / 60))} min.")
    uid = _with_db(lambda conn: users.sign_in(conn, name, req.password))
    if not uid:
        auth.note_failure(name, address)
        raise HTTPException(status_code=401, detail="That username and password don't match an active account.")
    auth.forget_failures(name)
    _start_session(request, response, uid)
    return {"ok": True}


@app.put("/api/auth/logout")
def log_out(request: Request, response: Response):
    if token := request.cookies.get(auth.COOKIE):
        _with_db(lambda conn: auth.end_session(conn, token))
    response.delete_cookie(auth.COOKIE, path="/")
    # Behind Authentik, its own session must end too, or the next page load signs straight back in.
    url = users.proxy_settings().logout_url if users.mode().startswith("proxy") else ""
    return {"ok": True, "logout_url": url}


@app.put("/api/auth/password")
def change_password(req: NewPassword, request: Request):
    _form_on()
    uid = users.user_id()
    keep = request.cookies.get(auth.COOKIE, "")
    _with_db(lambda conn: users.change_own_password(conn, uid, req.current, req.new, keep))
    return {"ok": True}


@app.get("/api/users")
def list_accounts():
    _admin()
    return {"users": _with_db(users.accounts)}


@app.put("/api/users")
def add_account(req: NewAccount):
    _admin()
    uid = _with_db(lambda conn: users.create(conn, req.username.strip(), req.password, req.is_admin, req.email))
    return {"id": uid, "users": _with_db(users.accounts)}


@app.patch("/api/users/{uid}")
def change_account(uid: int, req: AccountChange):
    me = _admin()
    _with_db(lambda conn: users.update(conn, uid, me, **req.model_dump(exclude_none=True)))
    return {"users": _with_db(users.accounts)}


@app.delete("/api/users/{uid}")
def delete_account(uid: int):
    me = _admin()

    def work(conn):
        users.delete(conn, uid, me)
        user_files.delete_all(conn, uid)  # the files it kept go with it
    _with_db(work)
    return {"users": _with_db(users.accounts)}


@app.get("/api/health")
def health():
    """Liveness probe for the container healthcheck, which also keeps both 24-hour limits on time."""
    radioid.delete_old_files()
    has_db = repeater_db.DB_PATH.exists()
    if has_db:
        repeater_db.get_connection().close()  # opening it deletes expired RepeaterBook results
    return {"status": "ok", "repeater_db": has_db}


@app.get("/api/hotspot-talkgroups")
def hotspot_talkgroups():
    """Return the BM hotspot talkgroup catalog grouped by category (empty if there is no list)."""
    return {
        "groups": bm_catalog_mod.load_catalog(),
        "category_order": bm_catalog_mod.CATEGORY_ORDER,
    }


_REFLECTOR_FIELDS = ("designator", "name", "country", "sponsor", "description")


def _all_reflectors(conn) -> dict:
    """DVRef's reflector lists, with FreeSTAR's NXDN, P25, YSF and M17 destinations that DVRef doesn't list, and
    DSTARInfo's D-STAR reflectors (DVRef's D-STAR lists are switched off)."""
    saved = repeater_db.dvref_reflectors(conn)
    out = {kind: list(rows) for kind, rows in saved.items() if kind != "dstar"}
    for name in ("freestar_reflectors", "dstarinfo_reflectors"):
        extra, _ = repeater_db.network_list(conn, name, {})
        _add_reflectors(out, extra)
    return out


def _add_reflectors(out: dict, extra) -> None:
    for kind, rows in (extra or {}).items():
        have = {str(r.get("designator") or "").strip() for r in out.get(kind, []) if isinstance(r, dict)}
        out.setdefault(kind, []).extend(r for r in rows if str(r.get("designator") or "").strip() not in have)


def _chosen_reflectors(chosen: dict) -> dict:
    """The saved reflectors the user ticked, in the order of the list, by kind."""
    if not any(chosen.values()):
        return {}
    conn = repeater_db.get_connection()
    try:
        saved = _all_reflectors(conn)
    finally:
        conn.close()
    out = {}
    for kind, numbers in chosen.items():
        want = {str(n).strip() for n in numbers}
        out[kind] = [r for r in saved.get(kind, []) if isinstance(r, dict) and str(r.get("designator") or "").strip() in want]
    return out


@app.get("/api/reflectors")
def reflectors():
    """DVRef's (and FreeSTAR's) reflector lists for the modes WaveX supports besides DMR, and when DVRef's was saved."""
    conn = repeater_db.get_connection()
    try:
        found = _all_reflectors(conn)
        last = conn.execute("SELECT MAX(at) FROM downloads WHERE service = 'dvref'").fetchone()[0]
        dstar = conn.execute("SELECT MAX(at) FROM downloads WHERE service = 'dstarinfo' AND ok = 1").fetchone()[0]
    finally:
        conn.close()
    return {"saved": {"dstar": dstar}, "lists": {kind: [{f: str(r.get(f) or "").strip() for f in _REFLECTOR_FIELDS} for r in rows
                             if isinstance(r, dict)]
                      for kind, rows in found.items()},
            "saved_at": last}


@app.get("/api/urfd-reflectors")
def urfd_reflectors():
    """DVRef's URFD multimode reflectors, for reference: their modules and modes. Never made into channels."""
    conn = repeater_db.get_connection()
    try:
        rows = repeater_db.dvref_urfd(conn)
        last = conn.execute("SELECT MAX(at) FROM downloads WHERE service = 'dvref'").fetchone()[0]
    finally:
        conn.close()
    return {"reflectors": dvref.urfd_reference(rows), "saved_at": last}


@app.get("/api/network-talkgroups")
def network_talkgroups():
    """TGIF's and SystemX's saved talkgroup lists, with the prefix WPSD dials each network by and when saved."""
    conn = repeater_db.get_connection()
    try:
        lists = {net: repeater_db.network_list(conn, net, []) for net in dmr_networks.NETWORKS}
    finally:
        conn.close()
    return {net: {**info, "download": dmr_networks.DOWNLOAD_OF[net], "max_dialled": dmr_networks.MAX_DIALLED,
                  "saved_at": lists[net][1], "talkgroups": [{"tg": n, "name": name} for n, name in lists[net][0]]}
            for net, info in dmr_networks.NETWORKS.items()}


class WpsdRead(BaseModel):
    url: str = Field(default="", max_length=200)   # blank: the saved address


@app.post("/api/wpsd/read")
def read_wpsd(req: WpsdRead):
    """Read the user's WPSD hotspot's settings with their own saved token; the address is saved when it works."""
    conn = repeater_db.get_connection()
    try:
        uid = users.user_id()
        url = req.url.strip() or users.get_settings(conn, uid).get("wpsd_url", "")
        try:
            found = wpsd.read(url, keys.get("wpsd"))
        except wpsd.WpsdError as e:
            raise HTTPException(status_code=400, detail=str(e))
        users.save_settings(conn, uid, {"wpsd_url": wpsd.base_url(url)})
    finally:
        conn.close()
    return found


@app.get("/api/codeplug-history/last")
def last_codeplug(firmware: Literal["factory", "wavex", "radiofoundry"] = "factory"):
    """What the last codeplug for this firmware held, or null."""
    conn = repeater_db.get_connection()
    try:
        return {"last": history.last(conn, users.user_id(), firmware)}
    finally:
        conn.close()


@app.get("/api/settings")
def read_settings():
    conn = repeater_db.get_connection()
    try:
        saved = users.get_settings(conn, users.user_id())
    finally:
        conn.close()
    return {"dmr_id": saved.get("dmr_id"), "nxdn_id": saved.get("nxdn_id") or None, "states": saved.get("states", []),
            "origin": saved.get("origin", ""), "max_miles": saved.get("max_miles", 0),
            "hide_unknown": saved.get("hide_unknown", True), "name_length": saved.get("name_length", 12),
            "firmware": saved.get("firmware", "factory"), "keep_copy": saved.get("keep_copy", True),
            "wpsd_url": saved.get("wpsd_url", ""),
            "selections": saved.get("selections") or {}}


@app.put("/api/settings")
def write_settings(req: Settings):
    conn = repeater_db.get_connection()
    try:
        users.save_settings(conn, users.user_id(), req.model_dump(exclude_none=True))
    finally:
        conn.close()
    return read_settings()


def _own(user: dict) -> dict:
    return {"radio_id": user["id"], "callsign": user["callsign"], "name": f"{user['fname']} {user['surname']}".strip(),
            "city": user["city"], "state": user["state"]}


@app.post("/api/lookup-user")
def lookup_user(req: LookupUserRequest):
    """
    Find a person in RadioID's lists by DMR ID, NXDN ID or call sign, and fill in the others. A DMR ID already looked
    up needs no download; a call sign is searched in RadioID's DMR list (about 17 MB) and NXDN list (about 1 MB),
    each downloaded once a day at most. A DMR ID and NXDN ID given together are taken as they are.
    """
    callsign = (req.callsign or "").strip().upper()
    if not (req.dmr_id or req.nxdn_id or callsign):
        raise HTTPException(status_code=400, detail="Enter a call sign, DMR ID or NXDN ID.")
    notes: list[str] = []

    def radioid_call(fn, *args):
        try:
            return fn(*args)
        except (OSError, ValueError) as e:
            raise HTTPException(status_code=502, detail=fetchers.explain("RadioID", e))

    conn = repeater_db.get_connection()
    try:
        person, dmr_ids, nxdn_ids, nxdn_id = None, [], [], req.nxdn_id or 0
        if req.dmr_id:
            person = repeater_db.find_own_id(conn, req.dmr_id)
            if person is None:
                user = radioid_call(radioid.lookup_user, req.dmr_id)
                if user is None:
                    raise HTTPException(status_code=404, detail=f"DMR ID {req.dmr_id} isn't in RadioID's list.")
                person = _own(user)
                repeater_db.save_own_id(conn, person)
            dmr_ids = [req.dmr_id]
        elif req.nxdn_id:
            user = radioid_call(radioid.lookup_nxdn, req.nxdn_id)
            if user is None:
                raise HTTPException(status_code=404, detail=f"NXDN ID {req.nxdn_id} isn't in RadioID's NXDN list.")
            callsign, nxdn_ids = user["callsign"].strip().upper(), [req.nxdn_id]
            found = radioid_call(radioid.ids_for_callsign, callsign)
            dmr_ids = [p["id"] for p in found]
            person = _own(found[0]) if found else {**_own(user), "radio_id": 0}
            if found:
                repeater_db.save_own_id(conn, person)
        else:
            found = radioid_call(radioid.ids_for_callsign, callsign)
            dmr_ids = [p["id"] for p in found]
            if found:
                person = _own(found[0])
                repeater_db.save_own_id(conn, person)

        # The NXDN ID, unless one was given: by the call sign in RadioID's NXDN list
        callsign = (person or {}).get("callsign", "").strip().upper() or callsign
        if not nxdn_id and callsign:
            known = repeater_db.find_own_nxdn(conn, callsign) if person is not None else None
            if known is not None:      # searched before: no download
                nxdn_ids = known
            else:
                try:
                    nxdn = radioid.ids_for_callsign(callsign, nxdn=True)
                except (OSError, ValueError) as e:
                    nxdn = None
                    notes.append("The NXDN ID couldn't be looked up: " + fetchers.explain("RadioID", e))
                if nxdn is not None:
                    nxdn_ids = [p["id"] for p in nxdn]
                    if person is None and nxdn:
                        person = {**_own(nxdn[0]), "radio_id": 0}
                    if person is not None:
                        repeater_db.save_own_nxdn(conn, callsign, nxdn_ids)
            nxdn_id = nxdn_ids[0] if nxdn_ids else 0
        if person is None:
            raise HTTPException(status_code=404, detail=f"{callsign} isn't in RadioID's DMR or NXDN lists.")
        if req.callsign and req.dmr_id and callsign != req.callsign.strip().upper():
            notes.append(f"DMR ID {req.dmr_id} is {callsign}'s, not {req.callsign.strip().upper()}'s.")
    finally:
        conn.close()
    return LookupUserResponse(dmr_id=person["radio_id"] or 0, nxdn_id=nxdn_id, dmr_ids=dmr_ids, nxdn_ids=nxdn_ids,
                              notes=notes, **{k: person[k] or "" for k in ("callsign", "name", "city", "state")})


def _city_abbrev(city: str, max_len: int = 12) -> str:
    """Strip punctuation/spaces from a city name, truncate to max_len."""
    import re
    return re.sub(r"['\-\. ]", "", town_name(city))[:max_len]


_freq_start = freq_start


def _analog_names(raw: list[dict], width: int = 12) -> list[str]:
    """
    Channel names for analog repeaters: with a call sign, "W1TOM HLY14694" (callsign_name). Without one, the town:
    "Bridgeport" alone, or "Bridgepor441" when the town has
    several. Repeaters in one town and the same MHz get as many digits as tell them apart
    ("Bridgep441.7"). Two on exactly the same frequency get a letter after it ("Bridgepo146b").
    """
    by_town: dict[str, list[float]] = {}
    for e in raw:
        by_town.setdefault(e["city"].casefold(), []).append(round(e["rx"], 4))  # "OTIS" is "Otis"
    names, used = [], set()
    for e in raw:
        if (e.get("callsign") or "").strip():   # "W1TOM HLY14694": call sign, town code, frequency
            base = callsign_name(e["callsign"], e["city"], e["rx"], width)
            name, n = base, 2
            while name in used:
                name = f"{base[:width - len(str(n))]}{n}"
                n += 1
            used.add(name)
            names.append(name)
            continue
        abbrev, rx, town = _city_abbrev(e["city"], width), round(e["rx"], 4), by_town[e["city"].casefold()]
        suffix = ""
        if len(town) > 1:
            others = [f for f in town if f != rx]
            places = next(n for n in range(5) if all(_freq_start(rx, n) != _freq_start(f, n) for f in others))
            suffix = _freq_start(rx, places)
            if "." in suffix:
                suffix = suffix.rstrip("0").rstrip(".")
        name, letter = abbrev[: width - len(suffix)] + suffix, ord("b")
        while name in used:
            name = abbrev[: width - len(suffix) - 1] + suffix + chr(letter)
            letter += 1
        used.add(name)
        names.append(name)
    return names


# The longest channel name each firmware keeps; zones are always builder.ZONE_NAME_LEN (16) and WaveX's talk group
# names 12 (csv_export). Every name uses all of it: the old name length setting is no longer read.
NAME_WIDTH = {"factory": 16, "wavex": csv_export.WAVEX_CHANNEL_NAME_LEN, "radiofoundry": radiofoundry.NAME_LEN}


def _saved_name_length() -> int:
    """The analog table shows names at the saved length; the codeplug uses the length sent with it."""
    return NAME_WIDTH.get(read_settings()["firmware"], 16)


def _tone_key(tone: str) -> str:
    tone = (tone or "").strip().upper()
    return "" if tone in ("", "NONE", "OFF", "CSQ") else tone.removesuffix("HZ").lstrip("0")


SAME_CHANNEL_MILES = 10


def _same_analog_channels(raw: list[dict], names: list[str]) -> dict:
    """
    One repeater listed twice, such as under two neighbouring towns: the same output, input and tone, in the
    same state, with both listings' own locations within SAME_CHANNEL_MILES. (Identical settings farther apart
    are usually two repeaters, so they are left alone, as are listings without a location.) Each is marked
    with the others. Only the plainest town name stays ticked (fewest words, then shortest: Hartland over
    East Hartland); the user can tick another instead.
    """
    groups: dict[tuple, list[int]] = {}
    for i, e in enumerate(raw):
        if e.get("where"):
            key = (e["state"], round(e["rx"], 4), round(e["tx"], 4), _tone_key(e["ctcss"]))
            groups.setdefault(key, []).append(i)
    clusters: list[list[int]] = []
    for members in groups.values():
        parent = {i: i for i in members}

        def root(i):
            while parent[i] != i:
                i = parent[i]
            return i
        for n, a in enumerate(members):
            for b in members[n + 1:]:
                if places.miles(raw[a]["where"], raw[b]["where"]) <= SAME_CHANNEL_MILES:
                    parent[root(b)] = root(a)
        found: dict[int, list[int]] = {}
        for i in members:
            found.setdefault(root(i), []).append(i)
        clusters += [c for c in found.values() if len(c) > 1]
    others: dict[int, list[str]] = {}
    unticked: set[int] = set()
    for members in clusters:
        keep = min(members, key=lambda i: (len(raw[i]["city"].split()), len(raw[i]["city"]), i))
        for i in members:
            others[i] = [f"{names[j]} ({raw[j]['callsign']})"
                         if raw[j]["callsign"] and not names[j].upper().startswith(raw[j]["callsign"].upper()) else names[j]
                         for j in members if j != i]
            if i != keep:
                unticked.add(i)
    return {"others": others, "unticked": unticked}


class DigitalRepeaterInfo(BaseModel):
    key: str
    mode: str          # P25, NXDN, YSF, DSTAR, M17
    callsign: str
    city: str
    state: str
    rx_freq: float
    tx_freq: float
    settings: Dict[str, Optional[str]]
    distance_miles: Optional[float] = None
    details: RepeaterDetails = RepeaterDetails()
    link: str = ""
    listed_by: List[str] = []   # RepeaterBook, RadioID: each must be credited where it is shown; "Yours": added by hand
    name: str = ""              # the name you gave one of your own


@app.post("/api/search-digital")
def search_digital(req: SearchAnalogRequest):
    """
    P25, NXDN, YSF, D-STAR and M17 repeaters for the states, for the WaveX export: RepeaterBook's (from the same download
    as the analog ones, deleted with them after 24 hours) first, then RadioID's P25, NXDN and D-STAR ones, which fill in
    a setting RepeaterBook lacks (an NXDN RAN, a D-STAR module). Searching never goes online.
    """
    distance_of = _distances(req)
    # One callsign can run the same frequency at several sites, so a list's own rows are all kept. A row from the second
    # list joins one from the first with the same mode, callsign, frequency and state, preferring the same town.
    found: list[dict] = []
    conn = repeater_db.get_connection()
    try:
        states = list(dict.fromkeys(loc.state for loc in req.locations if loc.state))
        # your own first: a listed repeater with the same mode, callsign, output and state joins yours, which wins
        for r in repeater_db.custom_repeaters(conn, states, _CUSTOM_DIGITAL):
            found.append({**r, "lat": None, "lon": None, "details": {}, "listed_by": ["Yours"],
                          "where": (r["mode"], r["callsign"].upper(), round(r["rx_freq"], 3), r["state"].lower()),
                          "town": r["city"].strip().lower(), "custom_name": r["name"]})
        for st in states:
            rr = [{"mode": r["mode"], "callsign": r["callsign"], "city": r["town"], "state": r["state"],
                   "rx_freq": r["rx_freq"], "tx_freq": r["tx_freq"], "lat": r["lat"], "lon": r["lon"], "details": {},
                   "settings": {"nac": r["nac"]} if r["mode"] == "P25" else {"ran": r["ran"]}}
                  for r in _rr_repeaters([st], "ham") if r["mode"] in ("P25", "NXDN")]
            for source, rows in (("RepeaterBook", repeater_db.fetched_digital_in(conn, st)),
                                 ("RadioID", repeater_db.radioid_digital_in(conn, st)), ("RadioReference", rr)):
                rows = [{**r, "where": (r["mode"], r["callsign"].upper(), round(r["rx_freq"], 3), r["state"].lower()),
                         "town": (r["city"] or "").strip().lower()} for r in rows if r["mode"] != "DMR"]  # DMR: own list
                same_row, kept = set(), []   # a list can name one repeater twice (RadioID under two IDs): once is enough
                for r in rows:
                    exact = (r["where"], r["town"], round(r["tx_freq"], 3), json.dumps(r["settings"], sort_keys=True))
                    if exact not in same_row:
                        same_row.add(exact)
                        kept.append(r)
                rows = kept
                left = []
                for same_town in (True, False):   # same-town pairs first, so another site can't take a row's match
                    for row in (rows if same_town else left):
                        have = next((h for h in found if h["where"] == row["where"] and source not in h["listed_by"]
                                     and (h["town"] == row["town"] or not same_town or "Yours" in h["listed_by"])),
                                    None)
                        if not have:
                            if same_town:
                                left.append(row)
                            else:
                                found.append({**row, "listed_by": [source]})
                            continue
                        have["listed_by"].append(source)
                        for k, v in row["settings"].items():  # the first list's value wins; the other fills gaps
                            if v not in (None, "") and have["settings"].get(k) in (None, ""):
                                have["settings"][k] = v
        kept = repeater_db.analog_kept(conn, states)
    finally:
        conn.close()
    out = []
    for row in found:
        distance = distance_of(row["city"], row["state"], row["lat"], row["lon"]) if distance_of else None
        if _too_far(distance, req):
            continue
        d = _repeater_details(row["details"])
        out.append(DigitalRepeaterInfo(
            key=f"{row['mode']}:{row['callsign']}:{row['rx_freq']:.5f}:{row['state']}:{row['city'] or ''}", mode=row["mode"],
            callsign=row["callsign"], city=row["city"] or "", state=row["state"], rx_freq=row["rx_freq"],
            tx_freq=row["tx_freq"], distance_miles=distance, listed_by=row["listed_by"],
            settings={k: (None if v in (None, "") else str(v)) for k, v in row["settings"].items()},
            details=d, link=user_lists.repeaterbook_link(d.model_dump()), name=row.get("custom_name", "")))
    out.sort(key=lambda r: (r.mode, r.state, r.rx_freq))
    return {"repeaters": out, "repeaterbook_until": kept["until"], "repeaterbook_expired": kept["expired"]}


@app.post("/api/search-analog")
def search_analog(req: SearchAnalogRequest):
    """
    Return analog FM amateur repeaters for the selected states from the local
    repeater database, which the user fills.

    Channel names use city name (like DMR repeaters), with a 3-digit frequency
    suffix appended when multiple repeaters share the same city name.
    """
    # Collect raw entries before name assignment
    seen: set[tuple] = set()
    raw: list[dict] = []  # {city, state, callsign, rx, tx, ctcss, region}

    distance_of = _distances(req)

    def _add(city: str, state: str, callsign: str, rx: float, tx: float, ctcss: str, region: str,
             from_repeaterbook: bool, lat=None, lon=None, details=None, custom=None, listed_by=""):
        # Deduplicate by callsign, frequency and town (catches the same repeater saved twice).
        # Fall back to freq+state when callsign is unknown, so same-frequency
        # repeaters in different states are NOT collapsed into one.
        if callsign:  # one callsign can run the same frequency at several sites: the town tells them apart
            key: tuple = (callsign.upper(), round(rx, 4), state.lower(), city.split(",")[0].strip().lower())
        else:
            key = (round(rx, 4), round(tx, 4), state)
        if key in seen:
            return
        seen.add(key)
        distance = distance_of(region, state, lat, lon) if distance_of else None
        if _too_far(distance, req):
            return
        raw.append({"distance": distance, "city": city.split(",")[0].strip(), "state": state,
                    "callsign": callsign, "rx": rx, "tx": tx,
                    "ctcss": ctcss or "None", "region": region,
                    "from_repeaterbook": from_repeaterbook, "where": places.coordinates(lat, lon),
                    "details": details or {}, "custom": custom, "listed_by": listed_by})

    # --- Your own FM repeaters first: a listed one with the same callsign and output in that state is left out ---
    unique_states = list(dict.fromkeys(loc.state for loc in req.locations))
    mine = _custom_in(unique_states, "FM")
    yours = {(r["callsign"].upper(), round(r["rx_freq"], 4), r["state"].lower()) for r in mine if r["callsign"]}
    for r in mine:
        _add(r["city"] or r["name"], r["state"], r["callsign"], r["rx_freq"], r["tx_freq"],
             r["settings"].get("tx_tone", "None"), r["city"], False, custom=r)

    # --- Source 1: local database ---
    try:
        conn = repeater_db.get_connection()
        for st in unique_states:
            db_rows = repeater_db.search_analog(conn, state=st)
            for r in db_rows:
                if r.callsign and (r.callsign.upper(), round(r.rx_freq, 4), (r.state or st).lower()) in yours:
                    continue   # you added this one yourself
                _add(r.city or st, r.state or st, r.callsign, r.rx_freq, r.tx_freq,
                     r.ctcss_encode or "None", r.city or st,
                     r.source in repeater_db.REPEATERBOOK_SOURCES, r.lat, r.lon, r.details)
        conn.close()
        # --- RadioReference's ham repeaters (your own downloads), when no list above has them ---
        for st in unique_states:
            listed = [(e["rx"], e["callsign"], e["ctcss"]) for e in raw if e["state"].lower() == st.lower()]
            for r in _rr_repeaters([st], "ham"):
                if r["mode"] in ("FM", "FMN") and not _same_listed(r["rx_freq"], r["callsign"], r["tone"], listed):
                    _add(r["town"], r["state"], r["callsign"], r["rx_freq"], r["tx_freq"], r["tone"] or "None",
                         r["county"], False, r["lat"], r["lon"], listed_by="RadioReference")
    except sqlite3.Error as e:
        print(f"[search-analog] DB error: {e}")
        raise HTTPException(status_code=500, detail=f"The saved repeater list couldn't be read ({e}). "
                                                    "The server's database may be damaged or busy; try again.")

    raw.sort(key=lambda r: (r["state"], r["rx"]))
    dmr_keys = _keys_in(list(dict.fromkeys(loc.state for loc in req.locations)), analog=False)

    # Names: the town, plus the start of the frequency when a town has several repeaters
    names = _analog_names(raw, _saved_name_length())
    same = _same_analog_channels(raw, names)
    results: list[AnalogRepeaterInfo] = []
    for i, (e, name) in enumerate(zip(raw, names)):
        details = _repeater_details(e["details"])
        mine_row = e["custom"]
        results.append(AnalogRepeaterInfo(
            custom=bool(mine_row), rx_tone=mine_row["settings"].get("rx_tone", "None") if mine_row else "None",
            name=mine_row["name"] if mine_row else name, callsign=e["callsign"], rx_freq=e["rx"], tx_freq=e["tx"],
            ctcss_encode=e["ctcss"], county_name=e["region"], state=e["state"],
            # closed and private repeaters start unticked, like ones the radio can't tell apart
            selected=bool(mine_row) or (i not in same["unticked"] and details.use not in ("CLOSED", "PRIVATE")),
            from_repeaterbook=e["from_repeaterbook"],
            also_dmr=bool(e["callsign"]) and _mode_key(e["callsign"], e["rx"]) in dmr_keys,
            distance_miles=e["distance"], same_channel=same["others"].get(i, []),
            details=details, link=user_lists.repeaterbook_link(details.model_dump()), listed_by=e["listed_by"],
        ))

    # RepeaterBook's repeaters are deleted 24 hours after they were downloaded: say when, and which states are gone
    conn = repeater_db.get_connection()
    try:
        kept = repeater_db.analog_kept(conn, [loc.state for loc in req.locations if loc.state])
    finally:
        conn.close()
    return {"repeaters": results, "repeaterbook_until": kept["until"], "repeaterbook_expired": kept["expired"]}


# ---------------------------------------------------------------------------
# Repeaters you add by hand, of any mode. Only your account sees them; they join the matching list in step 5,
# marked "Yours" and ticked, and replace a listed repeater with the same mode, callsign and output in that state.
# ---------------------------------------------------------------------------
CUSTOM_MODES = ("FM", "DMR", "P25", "NXDN", "YSF", "DSTAR", "M17", "GMRS")
_CUSTOM_DIGITAL = ("P25", "NXDN", "YSF", "DSTAR", "M17")


class CustomTalkgroup(BaseModel):
    id: int = Field(ge=1, le=16776415)
    slot: Literal[1, 2] = 1
    name: str = Field(default="", max_length=16)


class CustomRepeater(BaseModel):
    mode: Literal["FM", "DMR", "P25", "NXDN", "YSF", "DSTAR", "M17", "GMRS"]
    name: str = Field(min_length=1, max_length=40)
    callsign: str = Field(default="", max_length=12, pattern=r"^[A-Za-z0-9/ ]*$")
    city: str = Field(default="", max_length=60)
    state: str
    rx_freq: float = Field(gt=0, lt=2000)   # the repeater's output: what the radio receives
    tx_freq: float = Field(gt=0, lt=2000)   # its input: what the radio transmits on
    rx_tone: str = Field(default="None", pattern=_TONE)   # FM, GMRS: tone squelch
    tx_tone: str = Field(default="None", pattern=_TONE)   # FM, GMRS: the tone the repeater needs
    color_code: int = Field(default=1, ge=0, le=15)       # DMR
    network: str = Field(default="", max_length=40)       # DMR
    talkgroups: List[CustomTalkgroup] = Field(default=[], max_length=64)   # DMR
    nac: str = Field(default="", pattern=r"^([0-9A-Fa-f]{1,3})?$")        # P25
    ran: Optional[int] = Field(default=None, ge=0, le=63)                   # NXDN
    tg: Optional[int] = Field(default=None, ge=1, le=65519)                 # P25, NXDN: the talk group to call
    dgid_up: Optional[int] = Field(default=None, ge=0, le=99)               # YSF: sent
    dgid_down: Optional[int] = Field(default=None, ge=0, le=99)             # YSF: listened to
    module: str = Field(default="", pattern=r"^[A-Ea-e]?$")                 # D-STAR
    can: Optional[int] = Field(default=None, ge=0, le=15)                   # M17

    @model_validator(mode="after")
    def _fits_its_mode(self):
        self.name, self.callsign, self.city = self.name.strip(), self.callsign.strip().upper(), self.city.strip()
        if self.state not in _STATE_ABBREV:
            raise ValueError(f"unknown state {self.state!r}")
        self.rx_freq, self.tx_freq = round(self.rx_freq, 5), round(self.tx_freq, 5)
        if self.mode == "GMRS":
            if round(self.rx_freq, 3) not in mygmrs.REPEATER_OUTPUTS:
                raise ValueError("a GMRS repeater's output is one of 462.550, 462.575 ... 462.725 MHz")
        elif not user_lists.in_ham_bands(self.rx_freq, self.tx_freq):
            raise ValueError("both frequencies must be in the 2 m (144-148 MHz) or 70 cm (420-450 MHz) band, "
                             "which the DM-32UV can use")
        if self.mode in ("DMR", "DSTAR") and not self.callsign:
            raise ValueError(f"a {'D-STAR' if self.mode == 'DSTAR' else 'DMR'} repeater needs its callsign")
        return self

    def settings(self) -> dict:
        """What is kept for its mode."""
        m = self.mode
        if m in ("FM", "GMRS"):
            return {"rx_tone": self.rx_tone, "tx_tone": self.tx_tone}
        if m == "DMR":
            return {"color_code": self.color_code, "network": self.network.strip(),
                    "talkgroups": [t.model_dump() for t in self.talkgroups]}
        raw = {"P25": {"nac": self.nac.upper(), "tg": self.tg}, "NXDN": {"ran": self.ran, "tg": self.tg},
               "YSF": {"dgid_up": self.dgid_up, "dgid_down": self.dgid_down}, "DSTAR": {"module": self.module.upper()},
               "M17": {"can": self.can}}[m]
        return {k: str(v) for k, v in raw.items() if v not in (None, "")}


@app.get("/api/custom-repeaters")
def list_custom():
    conn = repeater_db.get_connection()
    try:
        return {"repeaters": repeater_db.custom_repeaters(conn), "max": repeater_db.CUSTOM_MAX}
    finally:
        conn.close()


def _save_custom(body: CustomRepeater, rid: Optional[int]):
    conn = repeater_db.get_connection()
    try:
        saved = repeater_db.save_custom(conn, {**body.model_dump(include={"mode", "name", "callsign", "city", "state",
                                                                         "rx_freq", "tx_freq"}),
                                               "settings": body.settings()}, rid)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        conn.close()
    if saved is None:
        raise HTTPException(status_code=404, detail="That repeater isn't one of yours, or it was deleted.")
    return saved


@app.post("/api/custom-repeaters")
def add_custom(body: CustomRepeater):
    return _save_custom(body, None)


@app.put("/api/custom-repeaters/{rid}")
def change_custom(rid: int, body: CustomRepeater):
    return _save_custom(body, rid)


@app.delete("/api/custom-repeaters/{rid}")
def remove_custom(rid: int):
    conn = repeater_db.get_connection()
    try:
        if not repeater_db.delete_custom(conn, rid):
            raise HTTPException(status_code=404, detail="That repeater isn't one of yours, or it was deleted.")
    finally:
        conn.close()
    return {"removed": 1}


def _custom_in(states: list[str], *modes: str) -> list[dict]:
    conn = repeater_db.get_connection()
    try:
        return repeater_db.custom_repeaters(conn, states, modes)
    finally:
        conn.close()


def _custom_dmr(row: dict) -> Repeater:
    s = row["settings"]
    return Repeater(
        callsign=row["callsign"], city=row["city"], state=row["state"], country="United States", rx_freq=row["rx_freq"],
        offset=round(row["tx_freq"] - row["rx_freq"], 5), color_code=int(s.get("color_code", 1)),
        network=s.get("network") or "", status="on-air",
        talkgroups=[Talkgroup(id=int(t["id"]), timeslot=int(t.get("slot", 1)), description=t.get("name", ""))
                    for t in s.get("talkgroups") or []],
        listed_by="Yours", tg_source="Yours" if s.get("talkgroups") else "")


@app.post("/api/search-gmrs")
def search_gmrs(req: SearchAnalogRequest):
    """Your GMRS repeaters (your own myGMRS exports) in the chosen states: nearest first when your location is known."""
    states = list(dict.fromkeys(loc.state for loc in req.locations if loc.state))
    distance_of = _distances(req)
    conn = repeater_db.get_connection()
    try:
        rows = repeater_db.gmrs_in(conn, states)
        mine = repeater_db.custom_repeaters(conn, states, ("GMRS",))
    finally:
        conn.close()
    out = []
    for r in mine:   # your own, first
        distance = distance_of(r["city"], r["state"]) if distance_of else None
        if _too_far(distance, req):
            continue
        s = r["settings"]
        out.append(GmrsInfo(key=f"custom:{r['id']}", name=r["name"], state=r["state"], rx_freq=r["rx_freq"],
                            tx_freq=r["tx_freq"], rx_tone=s.get("rx_tone", "None"), tx_tone=s.get("tx_tone", "None"),
                            access="Yours", distance_miles=distance))
    for r in rows:
        distance = distance_of("", r["state"], r["lat"], r["lon"]) if distance_of else None
        if _too_far(distance, req):
            continue
        out.append(GmrsInfo(
            key=f"{r['state']}|{r['mygmrs_id'] or r['name']}|{r['rx_freq']:.4f}", name=r["name"], state=r["state"],
            rx_freq=r["rx_freq"], tx_freq=r["tx_freq"], rx_tone=r["rx_tone"], tx_tone=r["tx_tone"],
            rx_tone_text=r["rx_tone_text"], tx_tone_text=r["tx_tone_text"], status=r["status"], access=r["access"],
            updated=r["updated"], notes=r["notes"], link=mygmrs.link(r["mygmrs_id"]), distance_miles=distance))
    for st in states:   # RadioReference's GMRS repeaters (your own downloads) no list above has
        listed = [(g.rx_freq, "", g.tx_tone) for g in out if g.state.lower() == st.lower()]
        for r in _rr_repeaters([st], "gmrs"):
            if _same_listed(r["rx_freq"], "", r["tone"], listed):
                continue
            listed.append((r["rx_freq"], "", r["tone"] or "None"))
            distance = distance_of("", r["state"], r["lat"], r["lon"]) if distance_of else None
            if _too_far(distance, req):
                continue
            out.append(GmrsInfo(
                key=f"rr:{r['ctid']}:{r['fid'] or ''}:{r['rx_freq']:.4f}", name=r["alpha"] or r["descr"] or r["town"],
                state=r["state"], rx_freq=r["rx_freq"], tx_freq=round(r["tx_freq"], 4), rx_tone="None",
                tx_tone=r["tone"] or "None", tx_tone_text=r["tone_text"], access="RadioReference",
                updated=r["updated"], notes=r["descr"][:200], distance_miles=distance))
    if distance_of:
        out.sort(key=lambda g: (g.distance_miles is None, g.distance_miles or 0, g.state, g.name))
    rr_states = {r.state.lower() for r in out if r.access == "RadioReference"}
    missing = [s for s in states if not any(r["state"].lower() == s.lower() for r in rows + mine)
               and s.lower() not in rr_states]
    return {"repeaters": out, "missing_states": missing}


@app.get("/api/radioreference/status")
def radioreference_status():
    """Whether this server can download from RadioReference (it has an application key). Never the key itself."""
    return {"configured": bool(radioreference.app_key()), "max_counties": radioreference.MAX_COUNTIES}


@app.post("/api/radioreference/counties")
def radioreference_counties(req: RRLogin):
    """The counties of the chosen states and RadioReference's tags. They're the same for everyone and hardly change, so
    they are stored (repeater_db.rr_lists): RadioReference is asked, with the user's own login (not saved), only for
    states never asked for, or when a stored list is RR_LIST_DAYS old and a login is given. Without a login, what is
    stored is answered, and `missing_states` names the rest."""
    states = [s for s in dict.fromkeys(req.states) if s in fetchers._FIPS]
    if not states:
        raise HTTPException(status_code=400, detail="Add at least one US state in step 3 first.")
    login = bool(req.username.strip() and req.password)
    conn = repeater_db.get_connection()
    try:
        stored = {st: repeater_db.rr_list(conn, f"counties:{st}") for st in states}
        tags, tags_fresh = repeater_db.rr_list(conn, "tags")
    finally:
        conn.close()
    ask = [st for st, (value, fresh) in stored.items() if value is None or (login and not fresh)]
    if ask and login:
        try:
            session = radioreference.Session(req.username, req.password, max_requests=2 + len(ask))
            found = radioreference.counties(session, ask)
        except radioreference.RRError as e:
            log_error("RadioReference counties", str(e))
            raise HTTPException(status_code=400, detail=str(e))
        conn = repeater_db.get_connection()
        try:
            for st in ask:
                stored[st] = ([c for c in found if c["state"] == st], True)
                repeater_db.save_rr_list(conn, f"counties:{st}", stored[st][0])
            if tags is None or not tags_fresh:   # the tags to pick from; without them every frequency is downloaded
                try:
                    tags = radioreference.tag_list(session)
                    repeater_db.save_rr_list(conn, "tags", tags)
                except (radioreference.RRError, httpx.HTTPError) as e:
                    log_error("RadioReference tags", str(e))
        finally:
            conn.close()
        ask = []
    elif ask and not any(value is not None for value, _ in stored.values()):
        raise HTTPException(status_code=400, detail="Enter your RadioReference username and password: the counties of "
                                                    f"{', '.join(ask)} haven't been asked for yet.")
    counties = [c for st in states for c in (stored[st][0] or [])]
    return {"counties": counties, "tags": tags or [], "missing_states": [st for st in ask if stored[st][0] is None]}


def _rr_repeaters(states: list[str], kind: str) -> list[dict]:
    """The account's own RadioReference downloads' ham ("ham") or GMRS ("gmrs") repeaters in these states, each with a
    town: its list's name when that is a place (RadioReference files most under the town), else the county."""
    conn = repeater_db.get_connection()
    try:
        rows = repeater_db.rr_in(conn, states)
    finally:
        conn.close()
    out = []
    for r in rows:
        if radioreference.repeater_kind(r) != kind:
            continue
        place = r["subcategory"] if not re.search(r"amateur|\bham\b|repeater|gmrs|ares|races|skywarn|club|county|statewide",
                                                  r["subcategory"] or "", re.I) else ""
        out.append({**r, "town": (place or r["county"] or "").strip()[:40],
                    "tx_freq": r["input"] or (r["rx_freq"] + 5 if kind == "gmrs" else r["rx_freq"])})
    return out


def _same_listed(rx: float, callsign: str, tone: str, others) -> bool:
    """A RadioReference repeater another list already has: the same output and callsign, or the same output and
    tone. Lists often name one machine by different callsigns (owner and trustee: RepeaterBook's N1ZUZ is
    RadioReference's N1KJB on 146.655 74.4), so a matching tone counts even when the callsigns differ."""
    for o_rx, o_call, o_tone in others:
        if abs(o_rx - rx) < 0.0006:
            if callsign and o_call and callsign.upper() == o_call.upper():
                return True
            if (tone or "None") == (o_tone or "None") and ((tone or "None") != "None" or not (callsign and o_call)):
                return True
    return False


def _rr_talkgroups(row: dict) -> list:
    try:
        tgs = json.loads(row.get("talkgroups") or "[]")
    except ValueError:
        return []
    return [t for t in tgs if isinstance(t, list) and len(t) == 3 and isinstance(t[0], int)]


@app.post("/api/search-scanner")
def search_scanner(req: SearchAnalogRequest):
    """Your RadioReference frequencies in the chosen states: nearest first when your location is known."""
    states = list(dict.fromkeys(loc.state for loc in req.locations if loc.state))
    distance_of = _distances(req)
    conn = repeater_db.get_connection()
    try:
        rows = repeater_db.rr_in(conn, states)
    finally:
        conn.close()
    out = []
    for r in rows:
        if radioreference.repeater_kind(r):
            continue   # a ham or GMRS repeater: in the repeater lists instead
        distance = distance_of("", r["state"], r["lat"], r["lon"]) if distance_of else None
        if _too_far(distance, req):
            continue
        key = f"{r['ctid']}|{r['kind']}|{r['fid'] or ''}|{r['rx_freq']:.5f}|{r['alpha']}"
        out.append(ScannerInfo(key=key, distance_miles=distance, tg_count=len(_rr_talkgroups(r)),
                               **{k: r[k] for k in ScannerInfo.model_fields if k in r and k not in ("key", "distance_miles")}))
    if distance_of:
        out.sort(key=lambda f: (f.distance_miles is None, f.distance_miles or 0))
    missing = [s for s in states if not any(r["state"].lower() == s.lower() for r in rows)]
    return {"frequencies": out, "missing_states": missing}


# Uploads use PUT and DELETE: a browser will not let another website send those here.
@app.get("/api/data")
def list_data():
    """The saved lists: everyone's, except RepeaterBook's, which each account sees only its own of. Anyone can delete
    their own; only an admin can delete the rest."""
    uid = users.user_id()
    admin = users.is_admin(uid)
    conn = repeater_db.get_connection()
    try:
        lists = repeater_db.list_uploads(conn)
        people = repeater_db.contacts_by_continent(conn)
    finally:
        conn.close()
    for entry in lists:
        for row in entry["per_state"]:
            row["mine"] = row["added_by"] is not None and row["added_by"] == uid
            row["can_delete"] = admin or row["mine"]
    return {"lists": lists, "stale_days": repeater_db.STALE_DAYS, "continents": list(continents.CONTINENTS),
            "contacts_by_continent": {c: people.get(c, 0) for c in continents.CONTINENTS}}


@app.put("/api/data")
async def upload_data(request: Request, state: Optional[str] = Query(default=None, max_length=40)):
    """Add a RepeaterBook or RadioID CSV, or a myGMRS KML export (with ?state=), sent as the request body."""
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk
        # a myGMRS export can carry owners' pictures (the page takes them out first): it may be larger than a CSV
        limit = mygmrs.MAX_BYTES if bytes(raw[:2000]).lstrip().lower().startswith((b"<?xml", b"<kml")) \
            else user_lists.MAX_BYTES
        if len(raw) > limit:
            raise HTTPException(status_code=413, detail=f"This file is larger than {limit // (1024 * 1024)} MB.")

    uid = users.user_id()

    if bytes(raw[:2000]).lstrip().lower().startswith((b"<?xml", b"<kml")):
        code = places.state_code(state or "")
        name = next((n for n, c in _STATE_ABBREV.items() if c == code), "")
        if not name:
            raise HTTPException(status_code=400, detail="Which state is this myGMRS file for? Its name should end "
                                                        "with the state, as myGMRS names it: myGMRS_repeaters_MA.kml.")

        def save_kml():
            rows, unusable = mygmrs.parse_kml(bytes(raw))
            conn = repeater_db.get_connection()
            try:
                return {"kind": "mygmrs", "state": name, "saved": repeater_db.save_gmrs(conn, name, rows, uid),
                        "unusable": unusable, "repeated": 0, "warning": ""}
            finally:
                conn.close()
        try:
            return await run_in_threadpool(save_kml)
        except mygmrs.GmrsError as e:
            raise HTTPException(status_code=400, detail=str(e))

    def work():
        kind, rows, unusable, warning = user_lists.parse(bytes(raw))
        conn = repeater_db.get_connection()
        try:
            saved = repeater_db.save_upload(conn, kind, rows, uid)
            return {"kind": kind, "saved": saved, "unusable": unusable, "repeated": len(rows) - saved,
                    "warning": warning}
        finally:
            conn.close()
    try:
        return await run_in_threadpool(work)
    except user_lists.ListError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.delete("/api/data/{kind}")
def delete_data(kind: str, state: Optional[str] = None, by: Optional[str] = Query(default=None, max_length=20)):
    """
    Delete a saved list, or with ?state= only that state of it. ?by= picks whose rows: "site" for what a site
    sent, or an account's id for its uploads. Without it, an admin deletes all of them and anyone else their own.
    """
    if kind not in repeater_db.UPLOADS:
        raise HTTPException(status_code=404, detail=f"There is no saved list called {kind!r}. "
                                                    f"Lists: {', '.join(repeater_db.UPLOADS)}.")
    uid = users.user_id()
    admin = users.is_admin(uid)
    if by is None:
        owner = repeater_db.ANYONE if admin else uid
    elif by == "site":
        owner = None
    elif by.isdigit():
        owner = int(by)
    else:
        raise HTTPException(status_code=400, detail=f"Whose rows to delete wasn't understood ({by!r}): "
                                                    "use \"site\" or an account's number.")
    if kind in repeater_db.PRIVATE and owner is None:
        owner = uid   # RepeaterBook's rows always belong to an account: "site" means your own download
    elif kind not in repeater_db.UPLOADABLE and kind not in repeater_db.PRIVATE and owner is not repeater_db.ANYONE:
        owner = None  # these lists only come from a site
    if not admin and owner != uid:
        raise HTTPException(status_code=403, detail="Only an admin can delete a list downloaded from a site "
                                                    "or uploaded by someone else.")
    conn = repeater_db.get_connection()
    try:
        return {"removed": repeater_db.delete_upload(conn, kind, state, owner)}
    finally:
        conn.close()


class KeyInput(BaseModel):
    key: str = Field(min_length=1, max_length=4096)


class RRCounty(BaseModel):
    ctid: int = Field(ge=1)
    name: str = Field(default="", max_length=80)
    state: str = Field(max_length=40)
    stid: Optional[int] = Field(default=None, ge=1)   # RadioReference's state id: saves asking for it


class FetchInput(BaseModel):
    states: List[str] = Field(default=[], max_length=fetchers.MAX_STATES)
    continents: List[str] = Field(default=[], max_length=len(continents.CONTINENTS))  # RadioID contacts only
    # RadioReference only: the counties, and the user's own login for this download (never saved or logged)
    counties: List[RRCounty] = Field(default=[], max_length=radioreference.MAX_COUNTIES)
    rr_username: str = Field(default="", max_length=100)
    rr_password: str = Field(default="", max_length=200, repr=False)
    rr_agencies: bool = True
    rr_trunked: bool = False
    rr_tags: List[int] = Field(default=[], max_length=200)   # RadioReference tag ids; none = every frequency
    rr_repeaters: bool = True   # with tag picks, the ham and GMRS repeaters too


_SERVICES = ("radioid", "repeaterbook", "brandmeister", "dvref")
_KEY_SERVICES = (*_SERVICES, "wpsd")   # wpsd: the user's hotspot, read in /api/wpsd/read (not a download)
_DOWNLOADS = (*_SERVICES, "radioid_contacts", "nedecn", "tgif", "freestar", "dstarinfo", "radioreference")
_WHOLE_LISTS = ("brandmeister", "dvref", "tgif", "freestar", "dstarinfo")  # downloads that take no states
_fetching = threading.Lock()
_progress: dict = {"running": False}  # how far the running download is, for the page's progress bar


def _report(done: int, total: int, text: str, wait: float = 0.0) -> None:
    _progress.update(done=done, total=total, text=text, wait_until=time.time() + wait if wait else 0.0)


def _known_service(service: str) -> None:
    if service not in _KEY_SERVICES:
        raise HTTPException(status_code=404, detail=f"{service!r} isn't a service with a key here. "
                                                    f"Services with keys: {', '.join(_KEY_SERVICES)}.")


@app.get("/api/me")
def who_am_i():
    """The signed-in account, and how this app signs people in."""
    conn = repeater_db.get_connection()
    try:
        me = users.get(conn, users.user_id()) or {}
    finally:
        conn.close()
    mode = users.mode()
    return {"id": me.get("id"), "username": me.get("username", ""), "is_admin": bool(me.get("is_admin")),
            "auth": mode, "has_password": bool(me.get("has_password")), "linked": bool(me.get("external_id")),
            "password_sign_in": mode != "none" and users.local_sign_in()}


@app.get("/api/keys")
def key_status():
    """Where each key comes from, never the key itself."""
    return {s: keys.find(s)[1] for s in _KEY_SERVICES}


@app.put("/api/keys/{service}")
def save_key(service: str, req: KeyInput):
    _known_service(service)
    if keys.find(service)[1] == "environment":
        raise HTTPException(status_code=409, detail="This key is set by the server's environment. Change it there.")
    values = {service: req.key.strip()}
    if not values[service]:
        raise HTTPException(status_code=400, detail="Enter a key.")
    try:
        keys.save(values)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return key_status()


@app.delete("/api/keys/{service}")
def delete_key(service: str):
    _known_service(service)
    keys.save({service: ""})
    return key_status()


@app.get("/api/download-ages")
def download_ages():
    """For each download box: how old its data is, when it is deleted, and when it can be downloaded again."""
    return fetchers.download_ages()


@app.get("/api/fetch-pauses")
def fetch_pauses():
    """Sites that asked for a pause, and until when (seconds since 1970), so the page can turn their buttons off."""
    now = time.time()
    return {s: until for s in ("repeaterbook", "dvref", *fetchers.NETWORK_SITES) if (until := fetchers.paused_until(s)) > now}


@app.put("/api/fetch/{service}")
def fetch_data(service: str, req: FetchInput):
    """Download from one site into the local database."""
    if service not in _DOWNLOADS:
        raise HTTPException(status_code=404, detail=f"{service!r} isn't a download this app has. "
                                                    f"Downloads: {', '.join(_DOWNLOADS)}.")
    states = list(dict.fromkeys(req.states))
    chosen = list(dict.fromkeys(req.continents))
    if unknown := [c for c in chosen if c not in continents.CONTINENTS]:
        raise HTTPException(status_code=400, detail=f"Unknown continent: {', '.join(unknown)}. "
                                                    f"Use one of: {', '.join(continents.CONTINENTS)}.")
    if chosen and service != "radioid_contacts":
        raise HTTPException(status_code=400, detail="Only contacts can be downloaded by continent.")
    if service == "radioreference":
        if not req.counties:
            raise HTTPException(status_code=400, detail="Choose at least one county under RadioReference first.")
        if unknown := [c.state for c in req.counties if c.state not in fetchers._FIPS]:
            raise HTTPException(status_code=400, detail=f"Not a state this app knows: {', '.join(unknown)}.")
        states = []
    elif chosen:
        states = []
    elif service not in _WHOLE_LISTS and not states:
        raise HTTPException(status_code=400, detail="Add at least one state in step 3 first.")
    if unknown := [s for s in states if s not in fetchers._FIPS]:
        raise HTTPException(status_code=400, detail=f"Not a state or province this app knows: {', '.join(unknown)}.")
    if not _fetching.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="A download is already running.")
    _progress.clear()
    _progress.update(running=True, service=service, done=0, total=0, text="Starting", wait_until=0.0)
    began = time.monotonic()
    log_line("DOWNLOAD", service, "started for " + (", ".join(f"{c.name or c.ctid}, {c.state}" for c in req.counties)
                                                    if service == "radioreference" else
                                                    ", ".join(chosen or states) or "everything"))
    try:
        if service == "brandmeister":
            messages = fetchers.fetch_brandmeister(_report)
        elif service == "dvref":
            messages = fetchers.fetch_dvref(_report)
        elif service == "nedecn":
            messages = _fetch_nedecn()
        elif service == "tgif":
            messages = fetchers.fetch_tgif(_report)
        elif service == "freestar":
            messages = fetchers.fetch_freestar(_report)
        elif service == "dstarinfo":
            messages = fetchers.fetch_dstarinfo(_report)
        elif service == "radioreference":
            messages = fetchers.fetch_radioreference([c.model_dump() for c in req.counties], req.rr_username,
                                                     req.rr_password, req.rr_agencies, req.rr_trunked, _report,
                                                     [t for t in req.rr_tags if 0 < t < 100000], req.rr_repeaters)
        elif chosen:
            messages = fetchers.fetch_continents(chosen, _report)
        else:
            messages = fetchers.fetch_states(service, states, _report)
        for m in messages:  # logged here too, in case the page was closed before the download ended
            if m.get("error"):
                log_error(f"download {service}", m["text"])
            else:
                log_line("DOWNLOAD", service, m["text"], 1000)
        log_line("DOWNLOAD", service, f"finished in {time.monotonic() - began:.0f} s, "
                                      f"{sum(bool(m.get('error')) for m in messages)} failed of {len(messages)}")
        return {"messages": messages}
    except fetchers.FetchError as e:
        log_error(f"download {service}", str(e))
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        _progress["running"] = False
        _fetching.release()


# --- Errors the user is shown, kept in the server's log ("ERROR ...") so they can be reviewed later ---
_ERROR_LIMIT = 30           # per account per minute, so a stuck page can't fill the log
_errors_sent: dict = {}     # account id -> times of recent reports


def log_error(where: str, text: str) -> None:
    """One line in the server's log: ERROR [account] where: text. Never given keys or passwords."""
    uid = users.user_id()
    now = time.time()
    recent = [t for t in _errors_sent.get(uid, []) if now - t < 60]
    if len(recent) >= _ERROR_LIMIT:
        return
    _errors_sent[uid] = recent + [now]
    log_line("ERROR", where or "page", text)


def log_line(kind: str, where: str, text: str, limit: int = 400) -> None:
    """One line in the server's log: KIND [account] where: text, for troubleshooting (read with
    docker logs ... | grep "^DOWNLOAD"). Never given keys, passwords or a person's own details."""
    uid = users.user_id()
    conn = repeater_db.get_connection()
    try:
        who = (users.get(conn, uid) or {}).get("username") or f"account {uid}"
    finally:
        conn.close()
    clean = lambda s, n: re.sub(r"[\x00-\x1f\x7f]+", " ", str(s)).strip()[:n]  # one line each, however it was sent
    print(f"{kind} [{clean(who, 40)}] {clean(where, 40)}: {clean(text, limit)}", flush=True)


class ErrorReport(BaseModel):
    where: str = Field(default="", max_length=60)
    text: str = Field(min_length=1, max_length=1000)


@app.post("/api/errors")
def report_error(req: ErrorReport):
    """An error the page showed, for the server's log."""
    log_error(req.where, req.text)
    return {"ok": True}


@app.get("/api/fetch-progress")
def fetch_progress():
    """How far the running download is: done of total steps (0 total: not known yet) and any wait."""
    p = dict(_progress)
    wait_until = p.pop("wait_until", 0.0)
    wait = max(0.0, wait_until - time.time()) if p.get("running") else 0.0
    return {"running": False, **p, "wait": round(wait)}


_LIMIT_WORDS = re.compile(r"left out|holds|show as numbers|more than", re.I)


# The 30 standard GMRS channels (47 CFR 95.1763): name, receive, transmit. 1-7 and 15-22 on 462 MHz, 8-14 on 467 MHz
# (narrow, FRS only), and the repeater channels 15R-22R (receive 462.550-462.725, transmit +5 MHz)
GMRS_SIMPLEX = tuple([(str(n + 1), round(462.5625 + 0.025 * n, 4), round(462.5625 + 0.025 * n, 4)) for n in range(7)]
                     + [(str(n + 8), round(467.5625 + 0.025 * n, 4), round(467.5625 + 0.025 * n, 4)) for n in range(7)]
                     + [(str(n + 15), round(462.550 + 0.025 * n, 4), round(462.550 + 0.025 * n, 4)) for n in range(8)]
                     + [(f"{n + 15}R", round(462.550 + 0.025 * n, 4), round(467.550 + 0.025 * n, 4)) for n in range(8)])


def _add_gmrs_simplex(codeplug, req: "GenerateRequest") -> None:
    """The 30 standard GMRS channels, without tones, in zone "GMRS Channels" in channel order (repeaters last)."""
    taken = {c.name for c in codeplug.channels}
    names = []
    for number, rx, tx in GMRS_SIMPLEX:
        base = f"GMRS {number}"[:req.name_length]
        name, n = base, 2
        while name in taken:
            name = f"{base[:req.name_length - len(str(n)) - 1]}-{n}"
            n += 1
        taken.add(name)
        names.append(name)
        codeplug.channels.append(Channel(
            name=name, channel_type="Analog", rx_freq=rx, tx_freq=tx, color_code=0, timeslot=1, tx_contact="None",
            rx_group="None", power="Low", dmr_id=req.callsign, narrow=number.isdigit() and 8 <= int(number) <= 14))
    codeplug.zones.append(Zone(name="GMRS Channels", channels=names))
    codeplug.notes.append("GMRS: the 30 standard GMRS channels in zone GMRS Channels (GMRS 1-22 simplex, 8-14 narrow, "
                          "FRS only; GMRS 15R-22R the repeater channels, input +5 MHz; no tones). LISTEN ONLY: the DM-32UV isn't certified for GMRS or FRS (FCC Part 95), so "
                          "don't transmit on these channels.")


def _add_gmrs(codeplug, req: "GenerateRequest") -> None:
    """The ticked GMRS repeaters, in the order listed, as full channels in zones GMRS, GMRS2 ... of 64."""
    if req.gmrs_simplex:
        _add_gmrs_simplex(codeplug, req)
    if not req.selected_gmrs:
        return
    taken = {c.name for c in codeplug.channels}
    names = []
    for g in req.selected_gmrs:
        base = re.sub(r"\s+", " ", g.name).strip()[:req.name_length] or f"GMRS {g.rx_freq:.3f}"[:req.name_length]
        name, n = base, 2
        while name in taken:
            name = f"{base[:req.name_length - len(str(n))]}{n}"
            n += 1
        taken.add(name)
        names.append(name)
        codeplug.channels.append(Channel(
            name=name, channel_type="Analog", rx_freq=g.rx_freq, tx_freq=g.tx_freq, color_code=0, timeslot=1,
            tx_contact="None", rx_group="None", power=req.power, dmr_id=req.callsign,
            ctcss_decode=g.rx_tone, ctcss_encode=g.tx_tone))
        parts = [x for x in (g.access, g.status, g.rx_tone != "None" and f"sends {g.rx_tone}",
                             g.tx_tone != "None" and f"needs {g.tx_tone}", g.updated and f"listing updated {g.updated}")
                 if x]
        lines = [f"- {name}: {g.name} {g.rx_freq:.4f}{', ' + g.state if g.state else ''}"
                 + (": " + "; ".join(parts) if parts else "")]
        if g.notes:
            lines.append(f"    Notes: {g.notes}")
        if g.link:
            lines.append(f"    {g.link}")
        codeplug.gmrs_details.append("\n".join(lines))
    for page, start in enumerate(range(0, len(names), 64)):
        codeplug.zones.append(Zone(name="GMRS" + (str(page + 1) if page else ""), channels=names[start:start + 64]))
    codeplug.notes.append(f"GMRS: {len(names)} channels from your myGMRS exports, in zone"
                          f"{'s GMRS ...' if len(names) > 64 else ' GMRS'}. LISTEN ONLY: the DM-32UV isn't certified "
                          "for GMRS (FCC Part 95E), so don't transmit on these channels.")


# RadioReference's tags and categories, gathered into a few zones a county (zone names stay short for the radio)
_SCANNER_GROUPS = (("Law", r"law|police|sheriff|correction|jail|constable|state patrol|trooper"),
                   ("Fire", r"fire"), ("EMS", r"ems|ambulance|hospital|medical|rescue"),
                   ("Air", r"aircraft|aviation|airport|air ops"), ("Mil", r"military|air force|army|navy|guard"),
                   ("Ops", r"emergency ops|public works|utilit|transport|school|interop|multi|dispatch|government"))


def _scanner_group(f: "ScannerInput") -> str:
    for text in (f.tags, f"{f.category} {f.subcategory} {f.source}", f.descr):
        for label, pattern in _SCANNER_GROUPS:
            if re.search(pattern, text, re.I):
                return label
    return "Other"


def _county_short(county: str) -> str:
    return re.sub(r"\s+(county|parish|borough|census area|city and borough)$", "", county.strip(), flags=re.I)


def _system_talkgroups(req: "GenerateRequest") -> dict:
    """sid -> (system name, "P25"/"DMR", talkgroups) for the ticked trunked control channels (encrypted ones were
    left out at download)."""
    sids = list(dict.fromkeys(f.sid for f in req.selected_scanner if f.kind == "trunk" and f.sid))
    if not sids:
        return {}
    conn = repeater_db.get_connection()
    try:
        rows = conn.execute(f"SELECT sid, category, mode, talkgroups FROM rr_freqs WHERE added_by IS ? AND kind = 'trunk' "
                            f"AND sid IN ({','.join('?' * len(sids))}) ORDER BY id", (users.user_id(), *sids)).fetchall()
    finally:
        conn.close()
    out = {}
    for r in rows:
        if r["sid"] not in out:
            kind, top = ("P25", 65535) if r["mode"] == "P25" else ("DMR", 16777215)
            out[r["sid"]] = (r["category"], kind, [t for t in _rr_talkgroups(dict(r)) if 1 <= t[0] <= top])
    return out


def _add_scanner(codeplug, req: "GenerateRequest") -> None:
    """The ticked RadioReference frequencies as receive-only channels, in zones "<County> <Law|Fire|EMS ...>" and, for
    WaveX, "<System> TRS" for trunked control channels. FM and DMR go into every export; P25, NXDN, the air band and
    trunked control channels only into WaveX, which can receive them."""
    if not req.selected_scanner:
        return
    wavex = req.firmware == "wavex"
    taken = {c.name for c in codeplug.channels}
    contacts = {c.dmr_id: c.name for c in codeplug.contacts if c.call_type == "Group Call"}
    zones: dict[str, list[str]] = {}
    left: dict[str, int] = {}
    systems = _system_talkgroups(req) if wavex else {}
    for f in req.selected_scanner:
        plain = f.mode in ("FM", "FMN", "DMR") and f.kind == "conv" and radioreference.receivable(f.rx_freq) == "radio"
        if not wavex and not plain:
            label = "trunked control channels" if f.kind == "trunk" else "air band" if f.mode == "AM" else f.mode
            left[label] = left.get(label, 0) + 1
            continue
        base = re.sub(r"\s+", " ", f.alpha or f.descr or f"{f.rx_freq:.4f}").strip()[:req.name_length]
        name, n = base, 2
        while name in taken:
            name = f"{base[:req.name_length - len(str(n))]}{n}"
            n += 1
        taken.add(name)
        ch = Channel(name=name, channel_type="Digital" if f.mode == "DMR" else "Analog", rx_freq=f.rx_freq,
                     tx_freq=f.rx_freq, color_code=0, timeslot=1, tx_contact="None", rx_group="None", power="Low",
                     dmr_id=req.callsign, ctcss_decode=f.tone or "None", narrow=f.mode == "FMN", rx_only=True)
        if f.mode == "DMR":
            ch.color_code = int(f.color_code) if f.color_code.isdigit() and int(f.color_code) <= 15 else 1
            ch.timeslot = 2 if f.slot.strip() == "2" else 1
            first = next((t for t in systems.get(f.sid, ("", "", []))[2] if t[0] <= 16776415), None) \
                if f.kind == "trunk" and not f.tg.strip() else None
            if first:   # a Tier III control channel: the system's first talk group, so it doesn't call 9
                f = f.model_copy(update={"tg": str(first[0])})
            if f.tg.isdigit() and 1 <= int(f.tg) <= 16776415:
                number = int(f.tg)
                if number not in contacts:
                    contacts[number] = (first[1] or f"TG {number}")[:16] if first else f"TG {number}"
                    if contacts[number] not in {c.name for c in codeplug.contacts}:
                        codeplug.contacts.append(Contact(name=contacts[number], dmr_id=number, call_type="Group Call"))
                ch.tx_contact = contacts[number]
        elif f.mode in ("AM", "P25", "NXDN"):
            marked = {"f26": 0, "f28": 0x80, "s35": [0, 0, 0, 0, 0]}
            if f.mode == "AM":
                ch.wavex = {"mode": 100, "wide": True, "rxTone": 0, "txTone": 0}
            elif f.mode == "P25":
                nac = csv_export._nac(f.nac)
                ch.wavex = {"mode": 3, "wide": False, "tg": int(f.tg) if f.tg.isdigit() and 1 <= int(f.tg) <= 65519 else 1,
                            "rxTone": 0, "txTone": 0}
                if nac is not None:
                    ch.wavex.update(rxTone=0x8000 | nac, txTone=0x8000 | nac, x=marked)
            else:
                ch.wavex = {"mode": 2, "wide": False, "tg": 1, "rxTone": 0, "txTone": 0}
                if f.ran is not None:
                    ch.wavex.update(rxTone=(f.ran + 1) | (f.ran + 1) << 8, x=marked)
        codeplug.channels.append(ch)
        if f.kind == "trunk":
            title = f"{(f.category or f.system or 'Trunked')[:12].strip()} TRS"
        else:
            county = _county_short(f.county)
            group = _scanner_group(f)
            title = f"{county[:max(4, 15 - len(group))].strip()} {group}"
        zones.setdefault(title, []).append(name)
    for title, names in zones.items():
        for page, start in enumerate(range(0, len(names), 64)):
            codeplug.zones.append(Zone(name=title + (str(page + 1) if page else ""), channels=names[start:start + 64]))
    count = sum(len(v) for v in zones.values())
    if count:
        codeplug.notes.append(
            f"RadioReference: {count} receive-only channels in {len(zones)} zone{'s' if len(zones) != 1 else ''} "
            f"({', '.join(list(zones)[:8])}{' ...' if len(zones) > 8 else ''}). Transmit is locked off on every one: "
            f"they are public safety and other licensed services, for listening only.")
    if left:
        codeplug.notes.append("RadioReference: left out, because this firmware can't receive them (WaveX can): "
                              + ", ".join(f"{n} {k}" for k, n in left.items()) + ".")
    for category, kind, tgs in systems.values():   # each trunked system's talkgroups: names for WaveX
        codeplug.tg_names += [{"type": kind, "number": t[0], "name": t[1]} for t in tgs]
        if tgs:
            codeplug.notes.append(f"{category}: {len(tgs)} {kind} talk group names from RadioReference"
                                  + (f" ({sum(t[2] for t in tgs)} partly encrypted)" if any(t[2] for t in tgs) else "")
                                  + "; fully encrypted ones were left out.")
    if wavex and any(f.kind == "trunk" for f in req.selected_scanner):
        codeplug.notes.append("Trunked systems: the TRS zones hold each site's control channels. On the radio, tune "
                              "one and turn trunking on (P25: the P25 trunking app; DMR Tier III: Settings > DMR & "
                              "digital > Trunking). WaveX follows P25 Phase 1 and DMR Tier III, receive only.")


def _limits(codeplug, req: "GenerateRequest") -> list[str]:
    """What the chosen radio firmware can't hold, in words; the same notes the README gets."""
    out: list[str] = []
    if req.firmware == "wavex":
        out += csv_export.wavex_problems(codeplug)
        try:
            _, notes = csv_export.build_wavex_project(
                codeplug, req.wavex_project, req.wavex_add_dmr_contacts, "", _chosen_reflectors(req.reflectors),
                req.hotspot_freq, req.hotspot_tx_freq, req.nxdn_id,
                [d.model_dump() for d in req.selected_digital] if req.export != "analog" else [], req.power)
        except (csv_export.WaveXProjectError, ValueError, KeyError, TypeError) as e:
            out.append(f"Your WaveX project couldn't be checked ({type(e).__name__}: {e}).")
            notes = []
        out += [n for n in notes if _LIMIT_WORDS.search(n) and n not in out]
        limit = csv_export.WAVEX_CONTACTS
    elif req.firmware == "radiofoundry":
        limit = 0
    else:  # Baofeng's factory CPS
        cp = type(codeplug)
        for count, most, what in ((len(codeplug.channels), cp.MAX_CHANNELS, "channels"),
                                  (len(codeplug.zones), cp.MAX_ZONES, "zones"),
                                  (len(codeplug.contacts), cp.MAX_CONTACTS, "talk group contacts"),
                                  (len(codeplug.rx_groups), cp.MAX_RX_GROUPS, "receive groups")):
            if count > most:
                out.append(f"{count} {what}: the factory CPS holds {most}, so its import may stop or leave the rest out.")
        for g in codeplug.rx_groups:
            if len(g.contacts) > cp.MAX_CONTACTS_PER_GROUP:
                out.append(f"Receive group {g.name} has {len(g.contacts)} talk groups: the radio keeps the first "
                           f"{cp.MAX_CONTACTS_PER_GROUP}.")
        limit = csv_export.FACTORY_CONTACTS
    if codeplug.address_book_left_out and limit:
        out.append(f"{codeplug.address_book_left_out:,} more people were chosen as contacts, but the radio holds "
                   f"{limit:,}: the ones farthest away are left out.")
    return out


def _sources_note(repeaters: list[Repeater]) -> str:
    """One README line: where each repeater's talkgroups came from, so old lists can be told from live ones."""
    by: dict[str, list[str]] = {}
    for r in repeaters:
        by.setdefault(_tg_source(r) or "none", []).append(f"{r.callsign} {r.city} {r.rx_freq:g}".strip())
    if not by:
        return ""
    words = {"BrandMeister": "BrandMeister's own settings", "NEDECN": "NEDECN's pages",
             "RadioID": "RadioID's list (entered by hand, may be old)", "none": "none known (network defaults)"}
    parts = []
    for source in ("BrandMeister", "NEDECN", "RadioID", "none"):
        if names := by.get(source):
            shown = ", ".join(names[:12]) + (f" and {len(names) - 12} more" if len(names) > 12 else "")
            parts.append(f"{words[source]}: {shown}")
    return "Where each repeater's talkgroups came from. " + "; ".join(parts) + "."


def _repeater_key(r: Repeater) -> str:
    """One callsign can run several sites on the same frequency, so the key includes the site."""
    return f"{r.callsign}:{r.rx_freq:.5f}:{r.tx_freq:.5f}:{r.color_code}:{r.state}:{r.city}".upper()


def _mode_key(callsign: str, rx_freq: float) -> tuple:
    """Listings with the same callsign and frequency are one repeater that works in both modes."""
    return (callsign.strip().upper(), round(rx_freq, 4))


def _keys_in(states: list[str], analog: bool) -> set[tuple]:
    """Callsign and frequency of every saved analog or DMR repeater in these states, read fresh each time."""
    conn = repeater_db.get_connection()
    try:
        if analog:
            return {_mode_key(r.callsign, r.rx_freq) for s in states for r in repeater_db.search_analog(conn, state=s) if r.callsign}
        return {_mode_key(r.callsign, r.rx_freq) for s in states for r in repeater_db.search_uploaded_dmr(conn, s)}
    finally:
        conn.close()


def _distances(req: DistanceLimit):
    """
    A function giving each repeater's distance in miles, or None if it cannot be placed.
    Returns None when no location was given.
    """
    if not req.origin.strip():
        return None
    try:
        origin = places.find_origin(req.origin)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except places.PlacesError as e:
        raise HTTPException(status_code=502, detail=str(e))

    def distance(city: str, state: str, lat=None, lon=None) -> Optional[float]:
        where = places.coordinates(lat, lon) or places.locate(city, state)
        return round(places.miles(origin, where), 1) if where else None
    return distance


def _too_far(distance: Optional[float], req: DistanceLimit) -> bool:
    """Repeaters that cannot be placed are kept unless the user asked to hide them."""
    if not req.max_miles:
        return False
    return req.hide_unknown if distance is None else distance > req.max_miles


def _fetch_nedecn() -> list[dict]:
    """NEDECN's sheet and repeater pages, at most once a day: they are a club's own website."""
    conn = repeater_db.get_connection()
    try:
        age = repeater_db.nedecn_age(conn)
    finally:
        conn.close()
    if age is not None and age < repeater_db.DAY:
        hours = max(1, round((repeater_db.DAY - age) / 3600))
        return [{"text": f"NEDECN's list was downloaded less than a day ago. It can be downloaded again in about {hours} h.",
                 "error": False}]
    uid = users.user_id()
    try:
        rows = nedecn.download(progress=_report)
    except nedecn.NedecnError as e:
        fetchers._log(uid, "nedecn", "", False)
        return [{"text": str(e), "error": True}]
    except httpx.HTTPError as e:
        fetchers._log(uid, "nedecn", "", False)
        return [{"text": f"Could not reach NEDECN ({e.__class__.__name__}). Try again later.", "error": True}]
    conn = repeater_db.get_connection()
    try:
        saved = repeater_db.replace_nedecn(conn, rows)
        repeater_db.log_download(conn, uid, "nedecn", "", True)
    finally:
        conn.close()
    with_groups = sum(1 for r in rows if r["talkgroups"])
    return [{"text": f"{saved} NEDECN repeaters saved, {with_groups} with talkgroups from their NEDECN pages.", "error": False}]


def _is_nedecn(network: str) -> bool:
    return "nedecn" in (network or "").lower()


def _with_nedecn(state: str, saved: list[Repeater], listed: list[dict]) -> list[Repeater]:
    """
    Use NEDECN's own list where it has the repeater: its talkgroups (RadioID's are older), color
    code, transmit frequency and coordinates. Matched by callsign and frequency, or for a NEDECN
    listing under a mistyped callsign, by both frequencies when only one listing has them.
    NEDECN repeaters that RadioID does not have are added.
    """
    if not listed:
        return saved
    unused = list(listed)

    def take(match: dict, r: Repeater) -> Repeater:
        unused.remove(match)
        r.offset = round(match["tx_freq"] - r.rx_freq, 5)
        r.color_code, r.network, r.nedecn = match["color_code"], r.network or "NEDECN", "listed"
        r.lat, r.lon = match["lat"], match["lon"]
        if match["talkgroups"]:
            r.talkgroups = [Talkgroup(tg, slot, name) for slot, tg, name in match["talkgroups"]]
            r.tg_source = "NEDECN"
        return r

    out = []
    for r in saved:
        same = [m for m in unused if m["callsign"] == r.callsign.upper() and abs(m["rx_freq"] - r.rx_freq) < 0.0006]
        if not same and _is_nedecn(r.network):
            both = [m for m in unused if abs(m["rx_freq"] - r.rx_freq) < 0.0006 and abs(m["tx_freq"] - r.tx_freq) < 0.0006]
            same = both if len(both) == 1 else []
        if same:
            out.append(take(same[0], r))
        else:
            if _is_nedecn(r.network):
                r.nedecn = "not listed"
            out.append(r)
    for m in unused:
        out.append(Repeater(
            callsign=m["callsign"], city=m["city"], state=state, country="United States", rx_freq=m["rx_freq"],
            offset=round(m["tx_freq"] - m["rx_freq"], 5), color_code=m["color_code"], network="NEDECN", status="on-air",
            talkgroups=[Talkgroup(tg, slot, name) for slot, tg, name in m["talkgroups"]],
            lat=m["lat"], lon=m["lon"], nedecn="listed", tg_source="NEDECN" if m["talkgroups"] else ""))
    return out


def _repeaters_in(state: str) -> list[Repeater]:
    """
    Saved DMR repeaters in one state: RadioID's with NEDECN's list applied, then RepeaterBook's on top. Searching
    never goes online.
    """
    conn = repeater_db.get_connection()
    try:
        saved = _with_nedecn(state, repeater_db.search_uploaded_dmr(conn, state), repeater_db.nedecn_in(conn, state))
        saved = _with_repeaterbook(saved, repeater_db.fetched_digital_in(conn, state, "DMR"))
        mine = [_custom_dmr(r) for r in repeater_db.custom_repeaters(conn, [state], ("DMR",))]
    finally:
        conn.close()
    # your own repeaters replace a listed one with the same callsign and output
    yours = {_mode_key(r.callsign, r.rx_freq) for r in mine}
    out = mine + [r for r in saved if _mode_key(r.callsign, r.rx_freq) not in yours]
    # RadioReference's ham DMR repeaters (your own downloads) that no list above has, by callsign and output
    have = {_mode_key(r.callsign, r.rx_freq) for r in out}
    for r in _rr_repeaters([state], "ham"):
        if r["mode"] != "DMR" or not r["callsign"] or _mode_key(r["callsign"], r["rx_freq"]) in have:
            continue
        have.add(_mode_key(r["callsign"], r["rx_freq"]))
        tg = int(r["tg"]) if str(r["tg"]).isdigit() and 1 <= int(r["tg"]) <= 16776415 else 0
        cc = int(r["color_code"]) if str(r["color_code"]).isdigit() and int(r["color_code"]) <= 15 else 1
        out.append(Repeater(
            callsign=r["callsign"], city=r["town"], state=r["state"], country="United States", rx_freq=r["rx_freq"],
            offset=round(r["tx_freq"] - r["rx_freq"], 5), color_code=cc, network="", status="on-air",
            talkgroups=[Talkgroup(id=tg, timeslot=2 if str(r["slot"]) == "2" else 1)] if tg else [],
            lat=r["lat"], lon=r["lon"], listed_by="RadioReference", tg_source="RadioReference" if tg else ""))
    return out


def _with_repeaterbook(saved: list[Repeater], listed: list[dict]) -> list[Repeater]:
    """
    RepeaterBook is the primary source for the repeaters it lists: its frequencies, color code, town and
    coordinates win. RadioID (or NEDECN) fills in the network and talkgroups, matched by callsign and output
    frequency; repeaters RepeaterBook doesn't list stay as they are, and ones only RepeaterBook lists are added
    without a network. Once RepeaterBook's data is deleted (24 hours) this is RadioID's list alone.
    """
    if not listed:
        return saved
    unused = list(listed)
    for r in saved:
        same = [m for m in unused if m["callsign"] == r.callsign.upper() and abs(m["rx_freq"] - r.rx_freq) < 0.0006]
        if not same:
            continue
        m = same[0]
        unused.remove(m)
        r.rx_freq, r.offset = m["rx_freq"], round(m["tx_freq"] - m["rx_freq"], 5)
        if m["settings"].get("color_code") is not None:
            r.color_code = m["settings"]["color_code"]
        r.city = m["city"] or r.city
        if m["lat"] is not None:
            r.lat, r.lon = m["lat"], m["lon"]
        r.listed_by = "RepeaterBook + " + (r.listed_by or "RadioID")
    for m in unused:
        if m["settings"].get("color_code") is None:
            continue  # a DMR repeater without a color code can't be programmed
        saved.append(Repeater(callsign=m["callsign"], city=m["city"], state=m["state"], country=m["country"],
                              rx_freq=m["rx_freq"], offset=round(m["tx_freq"] - m["rx_freq"], 5),
                              color_code=m["settings"]["color_code"], network="Not listed", status="on-air",
                              lat=m["lat"], lon=m["lon"], listed_by="RepeaterBook"))
    return saved


def _tg_source(r: Repeater) -> str:
    """Where a repeater's talkgroups came from; RadioID's list is the one left when no other source set it."""
    return r.tg_source or ("RadioID" if r.talkgroups else "")


def _bm_talkgroups(raw, names: dict[int, str]) -> list[Talkgroup]:
    """BrandMeister's static talkgroups for a device, as {talkgroup, slot} entries; bad entries are left out."""
    found = []
    for entry in raw if isinstance(raw, list) else []:
        if not isinstance(entry, dict):
            continue
        try:
            number, slot = int(entry.get("talkgroup") or 0), int(entry.get("slot") or 2)
        except (TypeError, ValueError):
            continue
        if number > 0:
            found.append(Talkgroup(id=number, timeslot=slot if slot in (1, 2) else 2, description=names.get(number, "")))
    return found


def _with_brandmeister_only(state: str, saved: list[Repeater], index: dict[str, list[dict]]) -> list[Repeater]:
    """
    Repeaters BrandMeister lists in this state that no saved list has (matched by callsign and output frequency).
    Only US repeaters (6-digit IDs 310xxx-316xxx, not hotspots) BrandMeister shows as linked (status 3), with a
    town and state it can read, in the ham bands.
    Their talkgroups are read from BrandMeister when the codeplug is made, or now if saved in the last day.
    """
    have = {(brandmeister.base_callsign(r.callsign), round(r.rx_freq, 3)) for r in saved}
    added = []
    for devices in index.values():
        for d in devices:
            if d.get("status") != brandmeister.STATUS_LINKED or not brandmeister.is_us_repeater_id(d.get("id")):
                continue  # not linked, a hotspot, or another country's (PR8AAA in "MA", Maranhão)
            place = brandmeister.place_of(d)
            if not place or place[1] != state:
                continue
            try:
                tx, rx, cc = float(d.get("tx")), float(d.get("rx")), int(d.get("colorcode"))
            except (TypeError, ValueError):
                continue
            call = brandmeister.base_callsign(d.get("callsign") or "")
            if not call or not 0 <= cc <= 15 or (call, round(tx, 3)) in have or not user_lists.in_ham_bands(tx, rx):
                continue
            have.add((call, round(tx, 3)))
            lat, lon = brandmeister.coordinates(d)
            added.append(Repeater(callsign=call, city=place[0], state=state, country="United States", rx_freq=tx,
                                  offset=round(rx - tx, 5), color_code=cc, network="BrandMeister", status="on-air",
                                  lat=lat, lon=lon, listed_by="BrandMeister"))
    return saved + added


def _bm_devices(problems: list[str], skipped: str) -> dict[str, list[dict]]:
    """BrandMeister's repeaters by callsign, from the device list saved by its download ({} when none)."""
    devices = _from_brandmeister(brandmeister.get_all_devices, brandmeister._load_api_key(), problems=problems,
                                 skipped=skipped)
    return brandmeister.build_repeater_index(devices) if devices else {}


@app.post("/api/search-repeaters")
def search_repeaters(req: SearchRepeatersRequest):
    # Search by state only; the user selects from results
    # Deduplicate by (callsign, rx_freq) — same trustee can have multiple repeaters
    seen: set[str] = set()
    all_repeaters: list[Repeater] = []
    unique_states = list(dict.fromkeys(loc.state for loc in req.locations if loc.state))

    distance_of = _distances(req)
    distances: dict[str, Optional[float]] = {}
    missing: list[str] = []
    out_of_band = 0
    problems: list[str] = []
    bm_index = _bm_devices(problems, "Repeaters weren't checked against BrandMeister (no ✓BM marks).")
    for state in unique_states:
        saved = _repeaters_in(state)
        if not saved:
            missing.append(state)
        for r in _with_brandmeister_only(state, saved, bm_index):
            if not user_lists.in_ham_bands(r.rx_freq, r.tx_freq):
                out_of_band += 1  # lists saved before this check was added can still hold them
                continue
            if req.networks and r.listed_by != "Yours" and not network_groups(r.network) & set(req.networks):
                continue   # your own are listed whatever networks are chosen
            key = _repeater_key(r)
            if distance_of:
                distances[key] = distance_of(r.city, r.state, r.lat, r.lon)
                if _too_far(distances[key], req):
                    continue
            if key not in seen:
                all_repeaters.append(r)
                seen.add(key)

    # A radio cannot tell apart two listings in one town on the same frequency and color code:
    # usually one repeater listed twice, or one listing out of date.
    channels: dict[tuple, list[Repeater]] = {}
    for r in all_repeaters:
        where = (round(r.rx_freq, 4), round(r.tx_freq, 4), r.color_code, r.state, r.city.casefold())
        channels.setdefault(where, []).append(r)

    def same_channel(r: Repeater) -> list[str]:
        where = (round(r.rx_freq, 4), round(r.tx_freq, 4), r.color_code, r.state, r.city.casefold())
        return [o.callsign for o in channels[where] if o is not r]

    # BrandMeister's own talkgroups where they were read in the last day; else they're read when the codeplug is made
    on_bm: set[int] = set()
    names = bm_catalog_mod.load_tg_names() if bm_index else {}
    for r in all_repeaters:
        if r.listed_by == "Yours":
            continue   # the talkgroups you gave are kept
        devices = brandmeister.devices_for(r.callsign, r.rx_freq, bm_index) if bm_index else []
        if not devices:
            continue
        on_bm.add(id(r))
        if r.nedecn == "listed":
            continue
        for d in devices:
            found = _bm_talkgroups(brandmeister.cached_device_talkgroups(d.get("id")), names) if d.get("id") else []
            if found:
                r.talkgroups, r.tg_source = found, "BrandMeister"
                break

    analog_keys = _keys_in(unique_states, analog=True)

    # Build response
    result: list[RepeaterInfo] = []
    for r in sorted(all_repeaters, key=lambda x: (x.state, x.city, x.rx_freq)):
        ts_summary = ", ".join(
            f"TS{tg.timeslot}:{tg.id}"
            for tg in r.talkgroups[:5]
        )
        if len(r.talkgroups) > 5:
            ts_summary += f" (+{len(r.talkgroups) - 5} more)"
        if not ts_summary:
            ts_summary = "defaults"

        result.append(RepeaterInfo(
            key=_repeater_key(r),
            callsign=r.callsign,
            city=r.city,
            state=r.state,
            rx_freq=r.rx_freq,
            tx_freq=r.tx_freq,
            color_code=r.color_code,
            network=r.network,
            timeslot_summary=ts_summary,
            bm_verified=id(r) in on_bm,
            talkgroup_count=len(r.talkgroups),
            # Without talkgroups the builder falls back to BrandMeister defaults, which
            # is a guess. Leave those for the user to pick.
            selected=bool(r.talkgroups),
            also_fm=_mode_key(r.callsign, r.rx_freq) in analog_keys,
            distance_miles=distances.get(_repeater_key(r)),
            same_channel=same_channel(r),
            nedecn=r.nedecn, listed_by=r.listed_by, tg_source=_tg_source(r),
            bm_later=id(r) in on_bm and r.nedecn != "listed" and r.tg_source != "BrandMeister",
        ))

    return {"repeaters": result, "missing_states": missing, "out_of_band": out_of_band, "problems": problems}


def _zone_title(choices: list[str], suffix: str, width: int) -> str:
    """The first of these names that fits with its page number, else the last one cut to fit."""
    for name in choices:
        if len(name) + len(suffix) <= width:
            return name + suffix
    return choices[-1][: width - len(suffix)].rstrip() + suffix


# ---------------------------------------------------------------------------
# My files: each account's generated codeplugs and uploaded radio files
# ---------------------------------------------------------------------------

def _slots(req, network: str) -> dict[int, int]:
    """The request's hotspot slots for one network, by talkgroup number ("bm:93" -> {93: 1})."""
    out = {}
    for key, slot in (getattr(req, "hotspot_slots", None) or {}).items():
        net, _, number = str(key).partition(":")
        if net == network and number.isdigit() and slot in (1, 2):
            out[int(number)] = slot
    return out


def _add_network_zones(codeplug, req: GenerateRequest) -> int:
    """
    An "HS TGIF" / "HS SystemX" zone for the talkgroups ticked on each other network: hotspot channels like the
    BrandMeister ones, dialled with the network's prefix digit, each zone ending with that network's disconnect.
    Returns how many were left out because the dial plan can't reach them.
    """
    if not any(req.network_tgs.values()):
        return 0
    conn = repeater_db.get_connection()
    try:
        names = {net: dict(map(tuple, repeater_db.network_list(conn, net, [])[0])) for net in req.network_tgs}
    finally:
        conn.close()
    contacts = {c.name for c in codeplug.contacts}
    channels = {c.name for c in codeplug.channels}
    numbers = {c.dmr_id: c.name for c in codeplug.contacts}
    left_out = 0

    def channel(name: str, number: int, slot: int = 2) -> None:
        if name not in contacts:
            codeplug.contacts.append(Contact(name=name, dmr_id=number, call_type="Group Call"))
            contacts.add(name)
            numbers[number] = name
        if name not in channels:
            codeplug.channels.append(Channel(
                name=name, channel_type="Digital", rx_freq=req.hotspot_freq,
                tx_freq=req.hotspot_tx_freq or req.hotspot_freq, color_code=1, timeslot=slot, tx_contact=name,
                rx_group="None", power="Low", tx_admit="Allow TX", dmr_id=req.callsign))
            channels.add(name)

    def unique(name: str, number: int) -> str:
        """A name not used by another number: else the number goes on the end."""
        if name not in contacts or numbers.get(number) == name:
            return name
        tail = f" {number % 1_000_000}"
        return name[:req.name_length - len(tail)].rstrip() + tail

    for net, info in dmr_networks.NETWORKS.items():
        ticked = req.network_tgs.get(net) or []
        if not ticked:
            continue
        prefix = req.network_prefix.get(net, info["prefix"])
        members, short = [], info["short"]
        for tg in ticked:
            number = dmr_networks.dialled(net, tg, prefix)
            if number is None:
                left_out += 1
                continue
            listed = names.get(net, {}).get(tg, "")
            if listed.upper().startswith(short + " "):  # "TGIF The Mothership" is not "TGIF TGIF The ..."
                listed = listed[len(short) + 1:]
            # "NEDR - Massachusetts Statewide" keeps both parts ("TGIF NEDR MA"); a leading "The" goes first
            listed = re.sub(r"^the\s+", "", listed.replace(" - ", " "), flags=re.I)
            name = numbers.get(number) or unique(make_hotspot_full_name(tg, listed, req.name_length, short, us=True),
                                                 number)
            channel(name, number, hotspot_slot(req, tg, _slots(req, net)))
            if name not in members:
                members.append(name)
        if not members:
            continue
        disc_number = dmr_networks.dialled(net, dmr_networks.DISCONNECT, prefix)
        disc = numbers.get(disc_number) or unique(f"{short} Disc", disc_number)
        channel(disc, disc_number)
        members = [m for m in members if m != disc]
        base = f"HS {info['label']}"
        for page_idx, offset in enumerate(range(0, len(members), 63)):
            codeplug.zones.append(Zone(
                name=_zone_title([base], "" if page_idx == 0 else str(page_idx + 1), ZONE_NAME_LEN),
                channels=members[offset:offset + 63] + [disc]))
        how = f"dialled with {prefix} in front" if prefix is not None else "dialled as they are"
        codeplug.notes.append(f"{base}: {len(members)} {info['label']} talkgroups for the hotspot, {how} "
                              f"(talkgroup 3100 is {dmr_networks.dialled(net, 3100, prefix)}).")
    if left_out:
        codeplug.notes.append(f"{left_out} talkgroups on other networks were left out: their numbers have 7 digits, "
                              f"which a hotspot's dial plan can't reach behind a prefix digit.")
    return left_out


def _files(work):
    conn = repeater_db.get_connection()
    try:
        return work(conn, users.user_id())
    except user_files.FileError as e:
        status = 404 if isinstance(e, user_files.FileGone) else 400
        raise HTTPException(status_code=status, detail=str(e))
    finally:
        conn.close()


def _files_answer(conn, uid) -> dict:
    return {"files": user_files.list_files(conn, uid), "usage": user_files.usage(conn, uid),
            "kinds": user_files.KINDS}


class FileRename(BaseModel):
    name: str = Field(min_length=1, max_length=user_files.NAME_LEN)


@app.get("/api/files")
def list_my_files():
    return _files(_files_answer)


@app.put("/api/files")
async def upload_my_file(request: Request, name: str = Query(default="", max_length=200)):
    """Keep a radio file, sent as the request body: a factory CPS .data save or a WaveX project."""
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > user_files.MAX_UPLOAD:
            raise HTTPException(status_code=413, detail=f"That file is too big: at most "
                                                        f"{user_files.MAX_UPLOAD // (1024 * 1024)} MB can be uploaded.")

    def work(conn, uid):
        kind, note = user_files.describe_upload(name, bytes(raw))
        same = user_files.find_same(conn, uid, kind, bytes(raw))
        saved = same or user_files.save(conn, uid, kind, name or "upload", bytes(raw), note)
        return {"saved": saved, "already_kept": same is not None, **_files_answer(conn, uid)}
    return await run_in_threadpool(_files, work)


@app.get("/api/files/{fid}")
def download_my_file(fid: int):
    info, path = _files(lambda conn, uid: user_files.read(conn, uid, fid))
    media = {"codeplug": "application/zip", "wavex": "application/json"}.get(info["kind"], "application/octet-stream")
    return FileResponse(path, media_type=media, filename=info["name"], headers={"Cache-Control": "no-store"})


@app.patch("/api/files/{fid}")
def rename_my_file(fid: int, req: FileRename):
    return _files(lambda conn, uid: (user_files.rename(conn, uid, fid, req.name), _files_answer(conn, uid))[1])


@app.delete("/api/files/{fid}")
def delete_my_file(fid: int):
    return _files(lambda conn, uid: (user_files.delete(conn, uid, fid), _files_answer(conn, uid))[1])


def _kept_wavex_project(fid: int) -> dict:
    """A WaveX project from My files, for the WaveX export."""
    info, path = _files(lambda conn, uid: user_files.read(conn, uid, fid))
    if info["kind"] != "wavex":
        raise HTTPException(status_code=400, detail="That file in My files is not a WaveX project.")
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"That WaveX project in My files can't be read from the server's "
                                                    f"disk ({e.strerror or type(e).__name__}).")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"That WaveX project in My files isn't valid JSON ({e}). "
                                                    "Save it again from the WaveX CPS and keep the new copy.")


@app.post("/api/generate")
def generate(req: GenerateRequest):
    # Names use every character the firmware allows (owner, 2026-12-31): WaveX 14 for channels, else 16
    req.name_length = NAME_WIDTH.get(req.firmware, 16)
    if req.firmware == "wavex":
        if req.wavex_project is None and req.wavex_project_file is not None:
            req.wavex_project = _kept_wavex_project(req.wavex_project_file)
        if req.wavex_project is None:
            raise HTTPException(status_code=400, detail="Choose your WaveX project file: in the WaveX CPS, read "
                                "your radio, then Backups > Save project.")
        if len(json.dumps(req.wavex_project)) > csv_export.WAVEX_PROJECT_MAX:
            raise HTTPException(status_code=400, detail="That WaveX project file is too big.")
        try:
            csv_export.check_wavex_project(req.wavex_project)
        except csv_export.WaveXProjectError as e:
            raise HTTPException(status_code=400, detail=str(e))
    else:
        req.wavex_project = None
    # Leave out whatever the chosen export does not include.
    if req.export == "digital":
        req.selected_analog = []
        req.selected_gmrs = []
        req.gmrs_simplex = False
    if (req.selected_gmrs or req.gmrs_simplex) and not req.gmrs_listen_only:
        raise HTTPException(status_code=400, detail="GMRS channels are added only after you confirm the warning that "
                                                    "they are for listening: the DM-32UV isn't certified for GMRS.")
    if req.selected_scanner and not req.scanner_listen_only:
        raise HTTPException(status_code=400, detail="RadioReference channels are added only after you confirm the "
                                                    "warning that they are receive only.")
    elif req.export == "analog":
        req.selected_repeaters, req.hotspot_tg_ids, req.manual_hotspot_tgs, req.network_tgs = [], [], [], {}
        req.include_contacts = False
        req.contact_continents = []
    if unknown := [c for c in req.contact_continents if c not in continents.CONTINENTS]:
        raise HTTPException(status_code=400, detail=f"Unknown continent: {', '.join(unknown)}. "
                                                    f"Use one of: {', '.join(continents.CONTINENTS)}.")

    # Read repeaters by state again (mirrors search endpoint)
    seen: set[str] = set()
    all_repeaters: list[Repeater] = []
    unique_states = list(dict.fromkeys(loc.state for loc in req.locations if loc.state))

    problems: list[str] = []   # what went wrong without stopping the codeplug: on the page and in the README
    bm_index = _bm_devices(problems, "Repeaters weren't filled in from BrandMeister.")
    for state in unique_states:
        for r in _with_brandmeister_only(state, _repeaters_in(state), bm_index):
            key = _repeater_key(r)
            if key not in seen and user_lists.in_ham_bands(r.rx_freq, r.tx_freq):
                all_repeaters.append(r)
                seen.add(key)

    # Filter to selected
    selected_set = {s.upper() for s in req.selected_repeaters}
    repeaters = [
        r for r in all_repeaters
        if _repeater_key(r) in selected_set
    ]

    other_digital = req.firmware == "wavex" and req.export != "analog" and bool(req.selected_digital)
    if (not repeaters and not req.selected_analog and not req.selected_gmrs and not req.gmrs_simplex and not req.selected_scanner
            and not req.hotspot_tg_ids
            and not req.manual_hotspot_tgs
            and not any(req.network_tgs.values()) and not other_digital):
        raise HTTPException(status_code=400, detail={"both": "No repeaters or talkgroups selected",
            "digital": "No DMR repeaters or talkgroups selected", "analog": "No analog repeaters selected"}[req.export])

    # BM data — use CSV catalog as primary TG name source; API for device verification
    bm_talkgroups: dict[int, str] = bm_catalog_mod.load_tg_names()
    bm_key = brandmeister._load_api_key()
    # Merge API names (API wins for any overlap, but CSV covers most)
    api_names = _from_brandmeister(brandmeister.get_all_talkgroups, bm_key, problems=problems,
                                   skipped="Talkgroup names came from the saved catalog only.")
    bm_talkgroups.update(api_names)

    # A BrandMeister repeater's static talkgroups come from BrandMeister's own device settings, ahead of RadioID's
    # list, which is entered by hand and often old. RadioID's list stays when BrandMeister has none or can't be read.
    # NEDECN repeaters keep NEDECN's own pages. GET /v2/device/{id}/talkgroup/ is the static config the sysop set.
    unasked: list[str] = []   # after a failure, the rest aren't asked: BrandMeister is likely down for them too
    bm_failed = False
    if bm_index:
        for rep in repeaters:
            if rep.nedecn == "listed" or rep.listed_by == "Yours":
                continue  # NEDECN's own pages give its talkgroups; your own repeaters keep the ones you gave
            bm_records = brandmeister.devices_for(rep.callsign, rep.rx_freq, bm_index)
            if not bm_records:
                continue
            if bm_failed:
                unasked.append(rep.callsign)
                continue
            for bm_dev in bm_records:
                dev_id = bm_dev.get("id")
                if not dev_id:
                    continue
                try:
                    raw_tgs = brandmeister.get_device_talkgroups(dev_id, bm_key)
                except (httpx.HTTPError, ValueError) as e:
                    kept = "It keeps RadioID's talkgroups." if rep.talkgroups else "Its channels have no talkgroups."
                    problems.append(f"{rep.callsign}'s BrandMeister talkgroups couldn't be read: "
                                    f"{fetchers.explain('BrandMeister', e)} {kept}")
                    bm_failed = True
                    break
                found = _bm_talkgroups(raw_tgs, bm_talkgroups)
                if found:
                    rep.talkgroups, rep.tg_source = found, "BrandMeister"
                    break  # use first device record that has TG data

    # Build request
    primary = req.locations[0] if req.locations else Location(city="", state="")
    cp_req = CodeplugRequest(
        dmr_id=req.dmr_id,
        callsign=req.callsign,
        city=primary.city,
        state=primary.state,
        country=req.country,
        networks=req.networks,
        max_repeaters=9999,  # web UI handles selection
        tx_power=req.power,
        include_hotspot=bool(req.hotspot_tg_ids),
        hotspot_freq=req.hotspot_freq,
        hotspot_tx_freq=req.hotspot_tx_freq,
        hotspot_talkgroup_ids=req.hotspot_tg_ids,
        hotspot_slots=_slots(req, "bm"),
        name_length=req.name_length,
    )

    # DVRef is the fallback for talkgroup names: after each network's own list, before RadioID's labels
    conn = repeater_db.get_connection()
    try:
        dvref_names = repeater_db.dvref_names(conn)
    finally:
        conn.close()
    for number, name in dvref_names.get("BM", {}).items():  # hotspot talkgroups BrandMeister's list lacks
        bm_talkgroups.setdefault(number, name)
    builder = CodeplugBuilder(cp_req, bm_talkgroups=bm_talkgroups, dvref_names=dvref_names)
    codeplug = builder.build(repeaters)
    if unasked:
        problems.append(f"{len(unasked)} more BrandMeister repeaters weren't asked after that, so they keep "
                        f"RadioID's talkgroups where it had them ({', '.join(unasked[:8])}"
                        f"{'…' if len(unasked) > 8 else ''}).")
    codeplug.notes += problems
    if note := _sources_note(repeaters):
        codeplug.notes.append(note)

    # --- Reorganize hotspot into per-category zones ---
    # The builder created a single "Hotspot" zone; replace it with category zones.
    _tg_category: dict[int, str] = {
        tg["id"]: cat
        for cat, tgs in bm_catalog_mod.load_catalog().items()
        for tg in tgs
    }
    _contact_to_tgid: dict[str, int] = {c.name: c.dmr_id for c in codeplug.contacts}

    # Disconnect channel name (TG 4000) — every HS zone gets this as last slot.
    # Initialized to None; sourced from the builder's hotspot zone if present,
    # otherwise created on demand below when manual TGs are added.
    disc_ch_name: str | None = None

    hotspot_zone = next((z for z in codeplug.zones if z.name == "Hotspot"), None)
    if hotspot_zone:
        codeplug.zones.remove(hotspot_zone)

        # All of them: the builder's own zone stops at 64, but the category zones page them
        all_hotspot = builder.hotspot_channels or hotspot_zone.channels
        for ch_name in all_hotspot:
            ch = next((c for c in codeplug.channels if c.name == ch_name), None)
            if ch and _contact_to_tgid.get(ch.tx_contact) == 4000:
                disc_ch_name = ch_name
                break

        # Group content channels by category (excluding disconnect)
        hs_cat_channels: dict[str, list[str]] = {}
        for ch_name in all_hotspot:
            if ch_name == disc_ch_name:
                continue
            ch = next((c for c in codeplug.channels if c.name == ch_name), None)
            if ch:
                tg_id = _contact_to_tgid.get(ch.tx_contact)
                cat = _tg_category.get(tg_id, "Wide Area") if tg_id else "Wide Area"
                hs_cat_channels.setdefault(cat, []).append(ch_name)

        # Emit zones: cap at 63 content channels per page, disconnect fills slot 64
        for cat in bm_catalog_mod.CATEGORY_ORDER:
            ch_names = hs_cat_channels.get(cat, [])
            if not ch_names:
                continue
            base = bm_catalog_mod.CATEGORY_ZONE_NAMES.get(cat, f"HS {cat}")
            for page_idx, offset in enumerate(range(0, len(ch_names), 63)):
                page = ch_names[offset:offset + 63]
                if disc_ch_name:
                    page = page + [disc_ch_name]
                suffix = "" if page_idx == 0 else str(page_idx + 1)
                codeplug.zones.append(Zone(
                    name=_zone_title([base, base.removesuffix(" TGs")], suffix, ZONE_NAME_LEN),
                    channels=page,
                ))

    # Inject manually entered hotspot talkgroups into "HS Manual TGs"
    if req.manual_hotspot_tgs:
        existing_contact_names = {c.name for c in codeplug.contacts}
        existing_channel_names = {c.name for c in codeplug.channels}
        new_channels: list[str] = []

        for mtg in req.manual_hotspot_tgs:
            name = mtg.name.replace("|", "").replace(",", "").strip()[:req.name_length]
            if not name or mtg.tg_id < 1:
                continue
            if name not in existing_contact_names:
                codeplug.contacts.append(Contact(
                    name=name, dmr_id=mtg.tg_id, call_type="Group Call"
                ))
                existing_contact_names.add(name)
            if name not in existing_channel_names:
                codeplug.channels.append(Channel(
                    name=name,
                    channel_type="Digital",
                    rx_freq=req.hotspot_freq,
                    tx_freq=req.hotspot_tx_freq or req.hotspot_freq,
                    color_code=1,
                    timeslot=hotspot_slot(req, mtg.tg_id, _slots(req, "bm")),
                    tx_contact=name,
                    rx_group="None",
                    power="Low",
                    tx_admit="Allow TX",
                    dmr_id=req.callsign,
                ))
                existing_channel_names.add(name)
                new_channels.append(name)

        if new_channels:
            # Manual zone always ends with disconnect — create one if the
            # builder didn't (case: manual TGs only, no catalog TGs selected).
            if not disc_ch_name:
                disc_ch_name = make_hotspot_contact_name(4000, req.name_length)
                if disc_ch_name not in {c.name for c in codeplug.contacts}:
                    codeplug.contacts.append(Contact(
                        name=disc_ch_name, dmr_id=4000, call_type="Group Call"
                    ))
                if disc_ch_name not in {c.name for c in codeplug.channels}:
                    codeplug.channels.append(Channel(
                        name=disc_ch_name,
                        channel_type="Digital",
                        rx_freq=req.hotspot_freq,
                        tx_freq=req.hotspot_tx_freq or req.hotspot_freq,
                        color_code=1,
                        timeslot=2,
                        tx_contact=disc_ch_name,
                        rx_group="None",
                        power="Low",
                        tx_admit="Allow TX",
                        dmr_id=req.callsign,
                    ))

            for page_idx, offset in enumerate(range(0, len(new_channels), 63)):
                page = new_channels[offset:offset + 63] + [disc_ch_name]
                suffix = "" if page_idx == 0 else str(page_idx + 1)
                codeplug.zones.append(Zone(
                    name=_zone_title(["HS Manual TGs", "HS Manual"], suffix, ZONE_NAME_LEN),
                    channels=page,
                ))

    left_out = _add_network_zones(codeplug, req)

    # Inject selected analog repeaters into per-state/band zones
    # Zone naming: "{ST} 2m Analog", "{ST} 70cm Analog"; overflow: "{ST} 2m Analog2"
    if req.selected_analog:
        existing_channel_names = {c.name for c in codeplug.channels}
        # Group channel names by (state_abbrev, band)
        zone_channels: dict[tuple[str, str], list[str]] = {}

        def _state_abbrev(state_full: str) -> str:
            abbrevs = {
                "Alabama":"AL","Alaska":"AK","Arizona":"AZ","Arkansas":"AR",
                "California":"CA","Colorado":"CO","Connecticut":"CT","Delaware":"DE",
                "Florida":"FL","Georgia":"GA","Hawaii":"HI","Idaho":"ID",
                "Illinois":"IL","Indiana":"IN","Iowa":"IA","Kansas":"KS",
                "Kentucky":"KY","Louisiana":"LA","Maine":"ME","Maryland":"MD",
                "Massachusetts":"MA","Michigan":"MI","Minnesota":"MN","Mississippi":"MS",
                "Missouri":"MO","Montana":"MT","Nebraska":"NE","Nevada":"NV",
                "New Hampshire":"NH","New Jersey":"NJ","New Mexico":"NM","New York":"NY",
                "North Carolina":"NC","North Dakota":"ND","Ohio":"OH","Oklahoma":"OK",
                "Oregon":"OR","Pennsylvania":"PA","Rhode Island":"RI","South Carolina":"SC",
                "South Dakota":"SD","Tennessee":"TN","Texas":"TX","Utah":"UT",
                "Vermont":"VT","Virginia":"VA","Washington":"WA","West Virginia":"WV",
                "Wisconsin":"WI","Wyoming":"WY","District of Columbia":"DC",
            }
            return abbrevs.get(state_full, state_full[:2].upper())

        renamed = iter(_analog_names([{"city": ar.town, "rx": ar.rx_freq, "callsign": ar.callsign}
                                      for ar in req.selected_analog if ar.town],
                                     req.name_length))
        for ar in req.selected_analog:
            name = (next(renamed) if ar.town else ar.name.strip())[:req.name_length]
            if not name:
                continue
            base, counter = name, 2
            while name in existing_channel_names:
                name = f"{base[:req.name_length - len(str(counter))]}{counter}"
                counter += 1
            existing_channel_names.add(name)
            codeplug.channels.append(Channel(
                name         = name,
                channel_type = "Analog",
                rx_freq      = ar.rx_freq,
                tx_freq      = ar.tx_freq,
                color_code   = 0,
                timeslot     = 1,
                tx_contact   = "None",
                rx_group     = "None",
                power        = req.power,
                dmr_id       = req.callsign,
                ctcss_decode = ar.ctcss_decode,
                ctcss_encode = ar.ctcss_encode,
            ))
            if ar.from_repeaterbook and ar.details != RepeaterDetails():
                codeplug.repeater_details.append(
                    _details_line(ar.callsign, ar.rx_freq, ar.town or ar.name, ar.state, ar.details, "FM"))
            st = _state_abbrev(ar.state) if ar.state else "XX"
            band = "2m" if 144 <= ar.rx_freq < 148 else "70cm"
            zone_channels.setdefault((st, band), []).append(name)

        # Build zones, splitting into pages of 64
        for (st, band), ch_names in sorted(zone_channels.items()):
            for page_idx, offset in enumerate(range(0, len(ch_names), 64)):
                page = ch_names[offset:offset + 64]
                suffix = "" if page_idx == 0 else str(page_idx + 1)
                zone_name = _zone_title([f"{st} {band} Analog", f"{st} {band} FM"], suffix, ZONE_NAME_LEN)
                codeplug.zones.append(Zone(name=zone_name, channels=page))

    _add_gmrs(codeplug, req)
    _add_scanner(codeplug, req)

    warnings = codeplug.validate()
    if warnings:
        print("[generate] warnings:", warnings)

    if (req.include_contacts or req.contact_continents) and req.firmware != "radiofoundry":
        conn = repeater_db.get_connection()
        try:
            people = repeater_db.saved_contacts(conn, unique_states if req.include_contacts else [],
                                                req.contact_continents)
        finally:
            conn.close()
        # More than the radio holds: your states first, then your country, then your continent, then the rest
        limit = csv_export.WAVEX_CONTACTS if req.firmware == "wavex" else csv_export.FACTORY_CONTACTS
        home, mine = {s.lower() for s in unique_states}, continents.continent_of(req.country)
        people.sort(key=lambda p: ((p["state"] or "").lower() not in home,
                                   (p["country"] or "").lower() != req.country.lower(),
                                   continents.continent_of(p["country"] or "") != mine))
        codeplug.address_book, codeplug.address_book_left_out = people[:limit], max(0, len(people) - limit)

    if req.check_only:  # before the download: what the radio can't hold, so the user can change it first
        return {"limits": _limits(codeplug, req), "channels": len(codeplug.channels), "zones": len(codeplug.zones),
                "contacts": len(codeplug.contacts), "problems": problems}

    # The server's local time (TZ in the compose file), in the README and the file name
    now = datetime.now()
    if req.firmware == "wavex":
        if req.export != "analog":
            label = {"P25": "P25", "NXDN": "NXDN", "YSF": "YSF", "DSTAR": "D-STAR", "M17": "M17"}
            codeplug.repeater_details += [_details_line(d.callsign, d.rx_freq, d.city, d.state, d.details, label[d.mode])
                                          for d in req.selected_digital if d.details != RepeaterDetails()]
        made_before, kept_zones = None, {}
        if req.wavex_keep_zones:   # zone names this app made for you before: any other zone in the project is yours
            conn = repeater_db.get_connection()
            try:
                made_before = history.zone_names(conn, users.user_id(), "wavex")
            finally:
                conn.close()
        write = functools.partial(csv_export.write_wavex_zip, project=req.wavex_project,
                                  made_before=made_before, kept=kept_zones,
                                  add_dmr_contacts=req.wavex_add_dmr_contacts,
                                  reflectors=_chosen_reflectors(req.reflectors), hotspot_mhz=req.hotspot_freq,
                                  hotspot_tx_mhz=req.hotspot_tx_freq, nxdn_id=req.nxdn_id,
                                  digital=[d.model_dump() for d in req.selected_digital]
                                  if req.export != "analog" else [], power=req.power)
    elif req.firmware == "radiofoundry":
        write = functools.partial(radiofoundry.write_zip, callsign=req.callsign, dmr_id=req.dmr_id,
                                  reflectors=_chosen_reflectors(req.reflectors), hotspot_mhz=req.hotspot_freq,
                                  hotspot_tx_mhz=req.hotspot_tx_freq, with_credits=csv_export._with_credits,
                                  nxdn_id=req.nxdn_id)
    else:
        write = csv_export.write_zip
    zip_bytes = write(
        codeplug, generated=now.strftime("%Y-%m-%d %H:%M"))
    if req.firmware == "wavex" and kept_zones.get("warnings"):   # your own zones: WaveX's warnings, on the page too
        problems += kept_zones["warnings"]

    import re
    safe_callsign = re.sub(r"[^A-Za-z0-9_-]", "", req.callsign) or "callsign"
    safe_callsign += {"wavex": "_WaveX", "radiofoundry": "_RadioFoundry"}.get(req.firmware, "") + now.strftime("_%Y-%m-%d_%H%M")
    filename = f"codeplug_{safe_callsign}.zip"
    headers = {"Content-Disposition": f'attachment; filename="{filename}"'}
    log_line("GENERATE", req.firmware, f"{len(codeplug.zones)} zones, {len(codeplug.channels)} channels, "
                                       f"{len(codeplug.contacts)} talk groups, {len(codeplug.address_book)} contacts"
             + (f"; problems: {' | '.join(problems)}" if problems else "") + (f"; warnings: {len(warnings)}" if warnings else ""),
             1000)
    if problems:  # shown on the page after the download; ASCII only, as headers must be
        headers["X-Codeplug-Problems"] = json.dumps(problems[:6], ensure_ascii=True)

    # Compared with the last codeplug for this firmware: big drops are flagged on the page
    conn = repeater_db.get_connection()
    try:
        diff = history.record(conn, users.user_id(), req.firmware, history.summarize(codeplug, _chosen_reflectors(req.reflectors)))
    finally:
        conn.close()
    if diff is not None:
        headers["X-Codeplug-Changes"] = json.dumps(diff, ensure_ascii=True, separators=(",", ":"))

    if req.keep_copy:  # in My files too; the download goes ahead even when there is no room
        digital = sum(ch.channel_type == "Digital" for ch in codeplug.channels)
        note = (f"{ {'wavex': 'WaveX', 'radiofoundry': 'RadioFoundry'}.get(req.firmware, 'Factory CPS')}: {len(codeplug.zones)} zones, "
                f"{len(codeplug.channels)} channels ({digital} DMR)"
                + (f", {len(codeplug.address_book):,} contacts" if codeplug.address_book else ""))
        conn = repeater_db.get_connection()
        try:
            kept = user_files.save(conn, users.user_id(), "codeplug", filename, zip_bytes, note)
            headers["X-Kept-File"] = str(kept["id"])
        except user_files.FileError as e:
            headers["X-Kept-Error"] = str(e)
        finally:
            conn.close()

    return StreamingResponse(iter([zip_bytes]), media_type="application/zip", headers=headers)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)


# ---------------------------------------------------------------------------
# Move your data to another copy (codeplug/transfer.py): export everything to one ZIP, bring it in elsewhere
# ---------------------------------------------------------------------------
@app.get("/api/export")
def export_my_data(contacts: bool = True):
    """This account's data and the shared lists, as one ZIP for another copy of CodePlugger (no keys, no passwords)."""
    import tempfile
    from starlette.background import BackgroundTask
    from codeplug import transfer
    uid = users.user_id()
    fd, name = tempfile.mkstemp(suffix=".zip")
    os.close(fd)
    conn = repeater_db.get_connection()
    try:
        transfer.export(conn, uid, Path(name), contacts=contacts)
        log_line("EXPORT", "move data", f"{os.path.getsize(name) / 1e6:.1f} MB" + ("" if contacts else ", without contacts"))
        who = re.sub(r"[^A-Za-z0-9_-]+", "-", str((users.get(conn, uid) or {}).get("username") or "me"))[:40]
    except Exception:
        os.unlink(name)
        raise
    finally:
        conn.close()
    return FileResponse(name, media_type="application/zip", headers={"Cache-Control": "no-store"},
                        filename=f"codeplugger-export-{who}-{datetime.now():%Y%m%d-%H%M}.zip",
                        background=BackgroundTask(os.unlink, name))


@app.put("/api/import")
async def import_my_data(request: Request):
    """An export from another copy, sent as the request body, brought into this account (transfer.import_)."""
    import tempfile
    from codeplug import transfer
    fd, name = tempfile.mkstemp(suffix=".zip")
    try:
        size = 0
        with os.fdopen(fd, "wb") as out:
            async for chunk in request.stream():
                size += len(chunk)
                if size > transfer.MAX_IMPORT:
                    raise HTTPException(status_code=413, detail=f"That file is too big: at most "
                                                                f"{transfer.MAX_IMPORT // (1024 * 1024)} MB.")
                out.write(chunk)
        uid = users.user_id()
        if not _fetching.acquire(blocking=False):
            raise HTTPException(status_code=409, detail="A download is running: bring the export in when it's done.")
        try:
            def work():
                conn = repeater_db.get_connection()
                try:
                    return transfer.import_(conn, uid, Path(name), admin=users.is_admin(uid))
                finally:
                    conn.close()
            result = await run_in_threadpool(work)
            log_line("IMPORT", "move data", f"{size / 1e6:.1f} MB: "
                     + ", ".join(f"{k} {v}" for k, v in result["imported"].items())
                     + (f"; notes: {' | '.join(result['notes'])}" if result["notes"] else ""), 1000)
            return result
        except transfer.TransferError as e:
            log_error("import", str(e))
            raise HTTPException(status_code=400, detail=str(e))
        finally:
            _fetching.release()
    finally:
        os.unlink(name)
