"""
RadioReference's Database Web Service (SOAP, https://api.radioreference.com/soap2/?wsdl&v=latest).

Approved for this app as a codeplug builder (2026-12-27). Rules from RadioReference's API pages:
- every call carries the app key and the END USER's own RadioReference username and password; each user needs an
  active Premium subscription. The password is never stored: it is used for the one download and then dropped
  ("You should never, ever hard-code a username and password ... A user ... should always be prompted").
- the app key belongs to this server's copy only: it is read from CODEPLUGGER_RADIOREFERENCE_APPKEY, never from the
  repository, and never shown, logged or returned.
- data goes only into that user's own codeplug: it is private to their account and deleted after 24 hours.
- no copy of the RadioReference website: only what a codeplug needs is kept.

Only conventional frequencies the DM-32UV can receive are kept (FM, narrow FM, DMR, P25 and NXDN, and AM in the
air band for WaveX), plus, when asked, the control channels of P25 Phase 1 and DMR Tier III trunked systems, which
WaveX can follow (receive only). Fully encrypted frequencies are left out.
"""

import json
import os
import re
import time
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

import httpx

ENDPOINT = "https://api.radioreference.com/soap2/index.php"   # the WSDL names http://; https keeps passwords private
NS = "http://api.radioreference.com/soap2"
VERSION = "18"            # the API version this was written against (wiki: Web Service3.1, latest = 18)
APPKEY_ENV = "CODEPLUGGER_RADIOREFERENCE_APPKEY"
SPACING = 1.0             # seconds between requests: RadioReference publishes no rate, so this is cautious
MAX_COUNTIES = 10         # counties in one download
MAX_REQUESTS = 400        # requests in one download, whatever the counties hold
USA = 1                   # RadioReference's country id for the United States (getCountryList)
USER_AGENT = "CodePluggerModified/1.0 (+https://github.com/Adarack/codeplugger-modified)"

_SOAP = "http://schemas.xmlsoap.org/soap/envelope/"
_ENC = "http://schemas.xmlsoap.org/soap/encoding/"
_XSI = "http://www.w3.org/2001/XMLSchema-instance"

# What the DM-32UV can receive (MHz): 2 m and 70 cm (and around), and the air band, which WaveX receives as AM.
RADIO_BANDS = ((136.0, 174.0), (400.0, 480.0))
AIR_BAND = (108.0, 136.0)


class RRError(Exception):
    """A problem worded for the user (RadioReference's own reason when it gave one)."""


def app_key() -> str:
    """This server's application key, or "" when none is set up."""
    return os.environ.get(APPKEY_ENV, "").strip()


def _value(el: ET.Element):
    """An answer element as Python: SOAP arrays become lists, structures dicts, numbers numbers."""
    if el.get(f"{{{_XSI}}}nil") == "true":
        return None
    kids = list(el)
    kind = el.get(f"{{{_XSI}}}type", "")
    if (el.get(f"{{{_ENC}}}arrayType") is not None or kind.endswith(":Array")
            or (kids and all(k.tag.rsplit("}", 1)[-1] == "item" for k in kids))):
        return [_value(k) for k in kids]
    if kids:
        return {k.tag.rsplit("}", 1)[-1]: _value(k) for k in kids}
    text = el.text or ""
    try:
        if kind.endswith(":int"):
            return int(text)
        if kind.endswith(":decimal") or kind.endswith(":float") or kind.endswith(":double"):
            return float(text)
    except ValueError:
        return None
    return text


def _param(name: str, value) -> str:
    if isinstance(value, bool):
        raise TypeError(name)
    if isinstance(value, int):
        return f'<{name} xsi:type="xsd:int">{value}</{name}>'
    if isinstance(value, float):   # a frequency (searchStateFreq)
        return f'<{name} xsi:type="xsd:decimal">{value:.4f}</{name}>'
    if isinstance(value, list):   # an array of ids (getCountiesByList)
        items = "".join(f'<item xsi:type="xsd:int">{int(v)}</item>' for v in value)
        return f'<{name} xsi:type="SOAP-ENC:Array" SOAP-ENC:arrayType="xsd:int[{len(value)}]">{items}</{name}>'
    return f'<{name} xsi:type="xsd:string">{escape(str(value))}</{name}>'


class Session:
    """One user's requests for one download: their own login, this server's app key, spaced and counted."""

    def __init__(self, username: str, password: str, key: str | None = None, spacing: float = SPACING,
                 max_requests: int = MAX_REQUESTS):
        self.username, self._password = username.strip(), password
        self._key = app_key() if key is None else key
        if not self._key:
            raise RRError("This server has no RadioReference application key set up, so RadioReference can't be "
                          "downloaded here. Its administrator sets it in the server's settings.")
        if not self.username or not password:
            raise RRError("Enter your RadioReference username and password. They're used for this download only "
                          "and never saved.")
        self.spacing, self.max_requests, self.requests, self._last = spacing, max_requests, 0, 0.0
        self.reused = 0   # answers taken from the store instead of asking RadioReference

    # Answers that describe how RadioReference's listings are arranged, never frequencies or talkgroups: a county's
    # and an agency's lists, a state's agencies and systems, a system's talkgroup categories, the system types and
    # modes. They hardly change, so with a store (fetchers.RRStore) they are kept STRUCTURE_DAYS and reused.
    STRUCTURE = {"getCountyInfo": "ctid", "getAgencyInfo": "aid", "getStateInfo": "stid", "getTrsTalkgroupCats": "sid",
                 "getTrsType": "id", "getTrsFlavor": "id", "getMode": "mode"}
    store = None

    def call(self, method: str, **params):
        if self.store is not None and method in self.STRUCTURE:
            name = f"{method}:{params.get(self.STRUCTURE[method])}"
            kept = self.store.get(name)
            if kept is not None:
                self.reused += 1
                return kept
            answer = self._ask(method, **params)
            self.store.put(name, answer)
            return answer
        return self._ask(method, **params)

    def _ask(self, method: str, **params):
        if self.requests >= self.max_requests:
            raise RRError(f"Stopped after {self.max_requests} requests to RadioReference, this app's limit for one "
                          f"download. Download fewer counties at a time.")
        auth = (f'<authInfo xsi:type="tns:authInfo">{_param("username", self.username)}'
                f'{_param("password", self._password)}{_param("appKey", self._key)}{_param("version", VERSION)}'
                f'{_param("style", "rpc")}</authInfo>')
        body = (f'<?xml version="1.0" encoding="UTF-8"?><SOAP-ENV:Envelope xmlns:SOAP-ENV="{_SOAP}" '
                f'xmlns:SOAP-ENC="{_ENC}" xmlns:xsi="{_XSI}" xmlns:xsd="http://www.w3.org/2001/XMLSchema" '
                f'xmlns:tns="{NS}" SOAP-ENV:encodingStyle="{_ENC}"><SOAP-ENV:Body><tns:{method}>'
                + "".join(_param(k, v) for k, v in params.items()) + auth + f"</tns:{method}></SOAP-ENV:Body></SOAP-ENV:Envelope>")
        wait = self._last + self.spacing - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self.requests += 1
        try:
            with httpx.Client(timeout=60, follow_redirects=False, headers={"User-Agent": USER_AGENT}) as client:
                r = client.post(ENDPOINT, content=body.encode("utf-8"), headers={
                    "Content-Type": "text/xml; charset=utf-8", "SOAPAction": f'"{NS}#{method}"'})
        finally:
            self._last = time.monotonic()
        try:
            root = ET.fromstring(r.content)
        except ET.ParseError:
            r.raise_for_status()
            raise RRError(f"RadioReference sent an answer to {method} that couldn't be read (HTTP {r.status_code}).")
        fault = root.find(f".//{{{_SOAP}}}Fault")
        if fault is not None:
            code = (fault.findtext("faultcode") or "").strip()
            text = (fault.findtext("faultstring") or "").strip() or "no reason given"
            if code.upper() == "AUTH" or re.search(r"password|username|login|subscri|premium|key", text, re.I):
                raise RRError(f"RadioReference refused the sign-in: {text.strip().rstrip('.')}. Check your username and password, and that "
                              f"your RadioReference Premium subscription is active.")
            raise RRError(f"RadioReference answered {method} with an error: {text}.")
        r.raise_for_status()
        answer = root.find(f".//{{{_SOAP}}}Body")
        resp = list(answer)[0] if answer is not None and len(answer) else None
        ret = resp.find("return") if resp is not None else None
        return _value(ret) if ret is not None else None


# ---------------------------------------------------------------------------
# Counties
# ---------------------------------------------------------------------------

def state_ids(s: Session) -> dict[str, int]:
    """US state name -> RadioReference state id (asked once a download)."""
    cache = s.__dict__.setdefault("_cache", {})
    if "state_ids" not in cache:
        info = s.call("getCountryInfo", coid=USA) or {}
        cache["state_ids"] = {st.get("stateName", ""): st.get("stid") for st in info.get("stateList") or [] if st.get("stid")}
    return cache["state_ids"]


def counties(s: Session, states: list[str]) -> list[dict]:
    """The counties of these states: [{ctid, name, state}]."""
    ids = state_ids(s)
    out = []
    for state in states:
        stid = ids.get(state)
        if not stid:
            continue
        info = s.call("getStateInfo", stid=stid) or {}
        for c in info.get("countyList") or []:
            if c.get("ctid"):
                out.append({"ctid": c["ctid"], "name": str(c.get("countyName") or "").strip(), "state": state, "stid": stid})
    return out


def tag_list(s: Session) -> list[dict]:
    """RadioReference's tags (Law Dispatch, Fire-Tac ...): [{id, name}], for the page's tag picks."""
    out = []
    for t in s.call("getTag", id=0) or []:
        if isinstance(t, dict) and str(t.get("tagId") or "").isdigit() and str(t.get("tagDescr") or "").strip():
            out.append({"id": int(t["tagId"]), "name": str(t["tagDescr"]).strip()})
    return sorted(out, key=lambda t: t["name"].lower())


# ---------------------------------------------------------------------------
# Frequencies
# ---------------------------------------------------------------------------

def tone_of(text) -> dict:
    """RadioReference's tone column: "100.0 PL", "244 DPL", "293 NAC", "NAC 293", "RAN 1", "CSQ" ..."""
    t = str(text or "").strip().upper()
    if m := re.fullmatch(r"(\d{2,3}\.\d)\s*(PL)?", t):
        return {"tone": f"{float(m.group(1)):.1f}"}
    if m := re.fullmatch(r"D?(\d{3})\s*(DPL|DCS)?", t):
        if m.group(2) or t.startswith("D"):
            return {"tone": f"D{m.group(1)}N"}
    if m := re.fullmatch(r"(?:NAC\s*([0-9A-F]{1,3})|([0-9A-F]{1,3})\s*NAC)", t):
        return {"nac": (m.group(1) or m.group(2)).upper()}
    if m := re.fullmatch(r"(?:RAN\s*(\d{1,2})|(\d{1,2})\s*RAN)", t):
        return {"ran": int(m.group(1) or m.group(2))}
    return {}


def kind_of(mode: str) -> str:
    """A RadioReference mode as one the app uses: FM, FMN, AM, DMR, P25, NXDN, or "" (not one the radio does,
    or marked encrypted: P25E, DMRE, DE ...)."""
    m = re.sub(r"[^A-Z0-9]", "", str(mode or "").upper())
    if not m or m in ("DE", "TELM", "CW", "USB", "LSB", "SSB") or (m.endswith("E") and m[:-1] in ("P25", "DMR", "NXDN", "FMN", "FM")):
        return ""
    if m in ("FM", "FMW", "WFM"):
        return "FM"
    if m == "FMN" or m == "NFM":
        return "FMN"
    if m == "AM":
        return "AM"
    if m.startswith("P25") or m.startswith("APCO"):
        return "P25"
    if m.startswith("DMR") or m == "MOTOTRBO" or m == "TRBO":
        return "DMR"
    if m.startswith("NXDN"):
        return "NXDN"
    return ""


GMRS_OUTPUTS = tuple(round(462.550 + 0.025 * n, 3) for n in range(8))   # 462.550 ... 462.725


def repeater_kind(row: dict) -> str:
    """"gmrs" for a GMRS repeater, "ham" for an amateur repeater (a 2 m or 70 cm repeater with its input, tagged Ham or
    listed as amateur radio), else "" (a scanner frequency). Those two join the repeater lists in step 5."""
    if row.get("kind") != "conv":
        return ""
    rx, inp = row.get("rx_freq") or 0, row.get("input") or 0
    if round(rx, 3) in GMRS_OUTPUTS and row.get("mode") in ("FM", "FMN") and (not inp or abs(inp - rx - 5) < 0.001):
        return "gmrs"
    if not inp or abs(inp - rx) < 0.001:
        return ""          # no input: a simplex frequency, which stays a scanner channel
    from .user_lists import in_ham_bands
    text = " ".join(str(row.get(k) or "") for k in ("tags", "category", "subcategory", "source"))
    if in_ham_bands(rx, inp) and re.search(r"\bham\b|amateur", text, re.I):
        return "ham"
    return ""


def receivable(mhz) -> str:
    """"" when the DM-32UV can't receive this, "air" for the air band (WaveX, AM), else "radio"."""
    try:
        f = float(mhz)
    except (TypeError, ValueError):
        return ""
    if any(lo <= f <= hi for lo, hi in RADIO_BANDS):
        return "radio"
    if AIR_BAND[0] <= f < AIR_BAND[1]:
        return "air"
    return ""


def _number(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _tag_text(s: Session, tags, cache: dict) -> str:
    """A frequency's tags as "Law Dispatch, Fire-Tac". Takes a list, one tag on its own, or tags given only by
    number (their names then come from one getTag call a download)."""
    if isinstance(tags, dict):
        tags = tags.get("item", tags)
    if not isinstance(tags, list):
        tags = [tags] if tags else []
    names = []
    for t in tags:
        text = str(t.get("tagDescr") or "").strip() if isinstance(t, dict) else ""
        tid = t.get("tagId") if isinstance(t, dict) else t
        if not text and tid not in (None, ""):
            text = _tag_names(s, cache).get(str(tid), "")
        if text and text not in names:
            names.append(text)
    return ", ".join(names)[:120]


def _tag_ids(tags) -> set[int]:
    """The tag numbers of a frequency, whatever shape its tags came in."""
    if isinstance(tags, dict):
        tags = tags.get("item", tags)
    if not isinstance(tags, list):
        tags = [tags] if tags else []
    out = set()
    for t in tags:
        tid = t.get("tagId") if isinstance(t, dict) else t
        if str(tid or "").strip().isdigit():
            out.add(int(str(tid).strip()))
    return out


def _modes(s: Session, cache: dict) -> dict:
    if "modes" not in cache:
        cache["modes"] = {str(m.get("mode")): str(m.get("modeName") or "") for m in s.call("getMode", mode=0) or []}
    return cache["modes"]


def _system_name(system: dict) -> str:
    """A trunked system's whole name for messages (RadioReference's double spaces made single)."""
    return re.sub(r"\s+", " ", str(system.get("sName") or "").strip()) or f"System {system.get('sid')}"


def _skip(cache: dict, why: str) -> None:
    """Counts a frequency left out, by reason: kept in the download's message on the server, for troubleshooting."""
    skipped = cache.setdefault("skipped", {})
    skipped[why] = skipped.get(why, 0) + 1


def _band(mhz) -> str:
    return f"{int(mhz // 100) * 100} MHz" if mhz else "no frequency"


def _freq_row(s: Session, f: dict, where: dict, cache: dict) -> dict | None:
    out_mhz = _number(f.get("out"))
    band = receivable(out_mhz)
    if not band:
        _skip(cache, f"outside the radio's bands ({_band(out_mhz)})")
        return None
    if int(f.get("enc") or 0) == 2:      # fully encrypted: nothing to hear
        _skip(cache, "encrypted")
        return None
    mode = str(f.get("mode") or "").strip()
    if mode.isdigit():
        mode = _modes(s, cache).get(mode, mode)
    kind = kind_of(mode)
    if band == "air" and kind in ("AM", "FM", "FMN"):
        kind = "AM"
    if not kind or (band == "air") != (kind == "AM"):
        _skip(cache, f"mode {mode or 'not given'}" + (" on the air band" if band == "air" else ""))
        return None
    tone = tone_of(f.get("tone"))
    tags = _tag_text(s, f.get("tags"), cache)
    return {**where, "kind": "conv", "fid": f.get("fid"), "rx_freq": out_mhz, "input": _number(f.get("in")),
            "mode": kind, "tone": tone.get("tone", ""), "nac": str(f.get("nac") or tone.get("nac") or ""),
            "ran": tone.get("ran"), "tone_text": str(f.get("tone") or "").strip()[:20],
            "alpha": str(f.get("alpha") or "").strip()[:30], "descr": str(f.get("descr") or "").strip()[:120],
            "callsign": re.sub(r"[^A-Z0-9/]", "", str(f.get("callsign") or "").upper())[:12],
            "tags": tags[:120], "enc": int(f.get("enc") or 0), "color_code": str(f.get("colorCode") or "").strip(),
            "tg": str(f.get("tg") or "").strip(), "slot": str(f.get("slot") or "").strip(),
            "updated": str(f.get("lastUpdated") or "")[:10]}


def _subcats(cats, where: dict) -> dict:
    """scid -> where its frequencies are (category, subcategory, location), from a county's or agency's details."""
    out = {}
    for cat in cats or []:
        if not isinstance(cat, dict):
            continue
        for sub in cat.get("subcats") or []:
            if isinstance(sub, dict) and sub.get("scid"):
                out[sub["scid"]] = {**where, "category": str(cat.get("cName") or "").strip()[:60],
                                    "subcategory": str(sub.get("scName") or "").strip()[:60],
                                    "lat": _number(sub.get("lat")) or where.get("lat"),
                                    "lon": _number(sub.get("lon")) or where.get("lon")}
    return out


def _cats(s: Session, cats, where: dict, cache: dict, progress, step, keep: set | None = None) -> list[dict]:
    """Every subcategory's frequencies, one request each; with `keep`, only those with one of these tags."""
    rows = []
    for scid, here in _subcats(cats, where).items():
        step(f"{where['source']}: {here['subcategory'] or here['category']}")
        for f in s.call("getSubcatFreqs", scid=scid) or []:
            if isinstance(f, dict) and (not keep or _tag_ids(f.get("tags")) & keep) \
                    and (row := _freq_row(s, f, here, cache)):
                rows.append(row)
    return rows


def _by_tags(s: Session, method: str, id_name: str, id_value: int, tags: list[int], places: dict, where: dict,
             cache: dict, step) -> list[dict]:
    """The frequencies with these tags, one request a tag (getCountyFreqsByTag / getAgencyFreqsByTag)."""
    names = cache.get("tags") or {}
    rows = []
    for tag in tags:
        step(f"{where['source']}: {names.get(str(tag)) or f'tag {tag}'}")
        for f in s.call(method, **{id_name: id_value, "tag": tag}) or []:
            here = places.get(f.get("scid")) if isinstance(f, dict) else None
            if isinstance(f, dict) and (row := _freq_row(s, f, here or {**where, "category": "", "subcategory": ""}, cache)):
                if not here and f.get("scid"):
                    row["_scid"] = f["scid"]   # listed elsewhere (an agency's list): named once its details are read
                rows.append(row)
    return rows


def _count_subcats(cats) -> int:
    return sum(len([x for x in (c.get("subcats") or []) if isinstance(x, dict) and x.get("scid")])
               for c in cats or [] if isinstance(c, dict))


TALKGROUPS_MAX = 1000   # a system's talkgroups kept (WaveX names 511 in all)


def _encrypted(t: dict) -> bool:
    """A talkgroup marked fully encrypted (enc 2; before version 15, a mode ending in E: "DE", "TE")."""
    if str(t.get("enc") or "").strip().isdigit():
        return int(t["enc"]) == 2
    return str(t.get("tgMode") or "").strip().upper().endswith("E")


def _tdma(t: dict) -> bool:
    """A talkgroup RadioReference marks as P25 Phase II (TDMA): its mode starts with T ("T", "TE")."""
    return str(t.get("tgMode") or "").strip().upper().startswith("T")


LOCAL_MILES = 50   # a wide-area system's talkgroup categories kept: those this close to the county


def _local_categories(s: Session, sid: int, cache: dict, center, county: str) -> set | None:
    """The talkgroup categories of a wide-area system (one with categories located far apart, like a statewide or
    nationwide one) that belong near this county: located within LOCAL_MILES of it, or unlocated and named after
    it. None for a local system, or when the county's location isn't known: then every category is kept."""
    from .places import miles
    if not center:
        return None
    if sid not in cache.setdefault("tg_cats", {}):
        cache["tg_cats"][sid] = [c for c in s.call("getTrsTalkgroupCats", sid=sid) or [] if isinstance(c, dict)]
    near, far, unlocated = set(), 0, []
    for c in cache["tg_cats"][sid]:
        lat, lon = _number(c.get("lat")), _number(c.get("lon"))
        if lat and lon:
            if miles(center, (lat, lon)) <= LOCAL_MILES:
                near.add(c.get("tgCid"))
            else:
                far += 1
        else:
            unlocated.append(c)
    if not far:
        return None
    name = re.sub(r"\s+county$", "", county.strip(), flags=re.I).lower()
    return near | {c.get("tgCid") for c in unlocated if name and name in str(c.get("tgCname") or "").lower()}


def _talkgroups(s: Session, system: dict, cache: dict, keep: set | None, center=None,
                county: str = "", phase1_only: bool = False) -> tuple[list[list], str]:
    """A system's talkgroups the radio could hear: [[number, name, enc], ...], fully encrypted ones, (with tag
    picks) other tags', and a wide-area system's far-away ones left out. The second value says why there are none
    ("" when RadioReference lists none)."""
    sid = system["sid"]
    if sid not in cache.setdefault("talkgroups", {}):
        cache["talkgroups"][sid] = [t for t in s.call("getTrsTalkgroups", sid=sid, tgCid=0, tgTag=0, tgDec=0) or []
                                    if isinstance(t, dict) and str(t.get("tgDec") or "").strip().isdigit()]
    listed = cache["talkgroups"][sid]
    cache.setdefault("tg_modes", set()).update(str(t.get("tgMode") or "").strip() for t in listed)
    if phase1_only and listed:   # a Phase II system: only its Phase I talkgroups can be heard
        phase1 = [t for t in listed if not _tdma(t)]
        if len(phase1) < len(listed):
            cache.setdefault("tdma", []).append(f"{_system_name(system)}: {len(listed) - len(phase1)}")
        if not phase1:
            return [], "P25 Phase II, every talkgroup TDMA: WaveX hears Phase I only"
        listed = phase1
    local = _local_categories(s, sid, cache, center, county) if listed else None
    if local is not None:
        here = [t for t in listed if t.get("tgCid") in local]
        if len(here) < len(listed):
            cache.setdefault("far", []).append(f"{_system_name(system)}: {len(listed) - len(here)} "
                                               f"talkgroups more than {LOCAL_MILES} miles away")
        if not here:
            return [], f"no talkgroups within {LOCAL_MILES} miles"
        listed = here
    clear = [t for t in listed if not _encrypted(t)]
    if keep:
        clear = [t for t in clear if _tag_ids(t.get("tags")) & keep]
    out = [[int(str(t["tgDec"]).strip()), str(t.get("tgAlpha") or t.get("tgDescr") or "").strip()[:30],
            1 if str(t.get("enc") or "") == "1" else 0] for t in clear][:TALKGROUPS_MAX]
    if listed and not out:
        return [], ("every talkgroup is encrypted" if not [t for t in listed if not _encrypted(t)]
                    else "no talkgroup has the tags you picked")
    return out, ""


def _trunk_rows(s: Session, system: dict, ctid: int, where: dict, cache: dict, keep: set | None = None) -> list[dict]:
    """The control channels (and alternates) of a trunked system's sites in this county, if WaveX can follow it and
    it has talkgroups the radio can hear: a system whose talkgroups are all encrypted is left out."""
    if "types" not in cache:
        cache["types"] = {t.get("sType"): str(t.get("sTypeDescr") or "") for t in s.call("getTrsType", id=0) or []}
    kind_text = cache["types"].get(system.get("sType"), "")
    full = _system_name(system)
    if re.search(r"project\s*25|p25|apco", kind_text, re.I):
        mode = "P25"
    elif re.search(r"\bdmr\b|tier\s*(iii|3)", kind_text, re.I):
        mode = "DMR"
    else:              # Motorola, EDACS, LTR, NXDN trunking ...: not ones WaveX follows
        cache.setdefault("left_out", []).append(f"{full} ({kind_text or 'unknown type'}: WaveX follows P25 and DMR Tier III)")
        return []
    # The flavor says which P25 phase or which DMR kind (Tier III, Connect Plus, Capacity Plus/Max ...): the type
    # alone doesn't. One request for every flavor, kept with the structure.
    if "flavors" not in cache:
        try:
            cache["flavors"] = {(f.get("sType"), f.get("sFlavor")): str(f.get("sFlavorDescr") or "")
                                for f in s.call("getTrsFlavor", id=0) or [] if isinstance(f, dict)}
        except (RRError, httpx.HTTPError):
            cache["flavors"] = {}
    flavor = cache["flavors"].get((system.get("sType"), system.get("sFlavor")), "")
    name = str(system.get("sName") or "").strip()[:60]
    both = f"{kind_text} {flavor}"
    # Phase II systems are kept for their Phase I talkgroups (RadioReference's mode "D"; "T" is TDMA)
    phase2 = bool(re.search(r"phase\s*(ii|2)", both, re.I))
    # DMR: Tier III, standard or not; Capacity Max (Motorola's own, though named "Tier 3") and the rest are left out
    if mode == "DMR" and (not re.search(r"tier\s*(iii|3)", both, re.I) or re.search(r"capacity\s*max", both, re.I)):
        if flavor:   # without the flavor list nothing is known: say nothing rather than guess
            cache.setdefault("left_out", []).append(f"{full} ({flavor}: WaveX follows DMR Tier III only)")
        return []
    # The sites first: a system with no control channel in the radio's bands (800 MHz ...) costs no more requests.
    sites = [x for x in s.call("getTrsSites", sid=system["sid"]) or [] if isinstance(x, dict)]
    here = [x for x in sites if x.get("siteCtid") == ctid] or sites[:10]
    controls, bands = [], set()
    for site in here:
        if int(site.get("tdma_cc") or 0):
            continue
        for f in site.get("siteFreqs") or []:
            use = str(f.get("use") or "").strip().lower()
            mhz = _number(f.get("freq"))
            if use not in ("c", "d", "a"):
                continue
            if receivable(mhz) != "radio":
                if mhz:
                    bands.add(_band(mhz))
                continue
            controls.append((site, f, use, mhz))
    if not controls:
        why = (f"control channels on {', '.join(sorted(bands))}: outside the radio's bands" if bands
               else "no control channel listed the radio can use")
        cache.setdefault("left_out", []).append(f"{full} ({why})")
        return []
    center = (where["lat"], where["lon"]) if where.get("lat") and where.get("lon") else None
    talkgroups, why = _talkgroups(s, system, cache, keep, center, where.get("county") or "", phase1_only=phase2)
    if why:
        cache.setdefault("left_out", []).append(f"{full} ({why})")
        return []
    rows = []
    for site, f, use, mhz in controls:
        rows.append({**where, "kind": "trunk", "fid": None, "rx_freq": mhz, "input": None, "mode": mode, "tone": "",
                     "nac": str(site.get("nac") or "").strip(), "ran": None, "tone_text": "",
                     "alpha": f"{name[:10]} {site.get('siteNumber') or ''}".strip()[:30],
                     "descr": f"{name}, site {site.get('siteNumber') or '?'} {str(site.get('siteDescr') or '').strip()}"
                              f" ({'control' if use in ('c', 'd') else 'alternate control'})"[:120],
                     "tags": "Trunked control", "enc": 0, "color_code": str(f.get("colorCode") or "").strip(),
                     "tg": "", "slot": "", "category": name, "subcategory": f"Site {site.get('siteNumber') or ''}",
                     "lat": _number(site.get("lat")) or where.get("lat"), "lon": _number(site.get("lon")) or where.get("lon"),
                     "system": f"{kind_text} {flavor}".strip()[:40], "updated": str(system.get("lastUpdated") or "")[:10],
                     "sid": system["sid"], "talkgroups": json.dumps(talkgroups, separators=(",", ":"))})
    return rows


def _tag_names(s: Session, cache: dict) -> dict:
    """RadioReference's tag names by id (as text), asked once a download."""
    if "tags" not in cache:
        try:
            cache["tags"] = {str(x.get("tagId")): str(x.get("tagDescr") or "").strip()
                             for x in s.call("getTag", id=0) or [] if isinstance(x, dict)}
        except RRError:
            cache["tags"] = {}
    return cache["tags"]


def _extra_repeaters(s: Session, county: dict, where: dict, places: dict, agency_ids: set, statewide: bool,
                     keep: set, cache: dict, step) -> list[dict]:
    """With tag picks, the county's ham and GMRS repeaters too (they join step 5's lists): the Ham tag's frequencies
    (one request, unless Ham is picked anyway) and the state's frequencies on the 8 GMRS repeater outputs
    (searchStateFreq, 8 requests a state, shared by its counties)."""
    rows = []
    ham = next((int(i) for i, n in _tag_names(s, cache).items() if n.lower() == "ham" and i.isdigit()), None)
    if ham and ham not in keep:
        rows += [r for r in _by_tags(s, "getCountyFreqsByTag", "ctid", county["ctid"], [ham], places, where, cache, step)
                 if repeater_kind(r) == "ham"]
    stid = county.get("stid") or state_ids(s).get(county["state"])
    if not stid:
        return rows
    found = cache.setdefault("gmrs", {})
    for mhz in GMRS_OUTPUTS:
        if (stid, mhz) not in found:
            step(f"{county['state']}: GMRS {mhz:.3f}")
            found[(stid, mhz)] = [f for f in s.call("searchStateFreq", stid=stid, freq=float(mhz), tone="") or []
                                  if isinstance(f, dict)]
        for f in found[(stid, mhz)]:
            here = f.get("ctid") == county["ctid"] or f.get("aid") in agency_ids or (statewide and not f.get("ctid"))
            if not here:
                continue
            row = _freq_row(s, f, places.get(f.get("scid")) or {**where, "category": "", "subcategory": ""}, cache)
            if row and repeater_kind(row) == "gmrs":
                rows.append(row)
    return rows


def county_rows(s: Session, county: dict, agencies: bool, trunked: bool, progress=lambda text: None,
                tags: list[int] | None = None, repeaters: bool = True) -> list[dict]:
    """Every frequency the radio can use in one county (and its agencies, and trunked control channels if asked).
    With `tags`, only frequencies with one of those tags: asked tag by tag, which takes far fewer requests than
    subcategory by subcategory (an agency with fewer subcategories than tags is still asked the old way)."""
    tags = sorted(set(tags or []))
    keep = set(tags)
    cache = s.__dict__.setdefault("_cache", {})
    info = s.call("getCountyInfo", ctid=county["ctid"]) or {}
    name = str(info.get("countyName") or county.get("name") or "").strip()
    where = {"ctid": county["ctid"], "county": name, "state": county["state"], "source": name,
             "lat": _number(info.get("lat")), "lon": _number(info.get("lon"))}
    if tags and _count_subcats(info.get("cats")) > len(tags):
        rows = _by_tags(s, "getCountyFreqsByTag", "ctid", county["ctid"], tags, _subcats(info.get("cats"), where),
                        where, cache, progress)
    else:
        rows = _cats(s, info.get("cats"), where, cache, progress, progress, keep)
    agency_list, trs_list = info.get("agencyList") or [], info.get("trsList") or []
    statewide = re.fullmatch(r"statewide", name, re.I) is not None
    if statewide:   # RadioReference lists statewide frequencies under the state's own agencies and systems
        stid = county.get("stid") or state_ids(s).get(county["state"])
        state = (s.call("getStateInfo", stid=stid) or {}) if stid else {}
        agency_list = list(agency_list) + list(state.get("agencyList") or [])
        trs_list = list(trs_list) + list(state.get("trsList") or [])
    agency_places, agency_ids = {}, set()
    if agencies or statewide:
        for agency in agency_list:
            if not isinstance(agency, dict) or not agency.get("aid"):
                continue
            a = s.call("getAgencyInfo", aid=agency["aid"]) or {}
            aw = {**where, "source": str(a.get("agencyName") or agency.get("aName") or "").strip()[:60],
                  "lat": _number(a.get("lat")) or where["lat"], "lon": _number(a.get("lon")) or where["lon"]}
            agency_places.update(_subcats(a.get("cats"), aw))
            agency_ids.add(agency["aid"])
            if tags and _count_subcats(a.get("cats")) > len(tags):
                rows += _by_tags(s, "getAgencyFreqsByTag", "aid", agency["aid"], tags, _subcats(a.get("cats"), aw),
                                 aw, cache, progress)
            else:
                rows += _cats(s, a.get("cats"), aw, cache, progress, progress, keep)
    if tags and repeaters:
        rows += _extra_repeaters(s, county, where, {**_subcats(info.get("cats"), where), **agency_places}, agency_ids,
                                 statewide, keep, cache, progress)
    if trunked:
        for system in trs_list:
            if isinstance(system, dict) and system.get("sid"):
                progress(f"{name}: {system.get('sName') or 'trunked system'}")
                rows += _trunk_rows(s, system, county["ctid"], where, cache, keep)
    for r in rows:   # the county's by-tag answer also has some agencies' frequencies: name them by their agency
        scid = r.pop("_scid", None)
        if scid in agency_places:
            p = agency_places[scid]
            r.update(source=p["source"], category=p["category"], subcategory=p["subcategory"],
                     lat=p["lat"] if p["lat"] is not None else r["lat"], lon=p["lon"] if p["lon"] is not None else r["lon"])
    seen, out = set(), []
    for r in rows:   # one frequency listed twice (a county and an agency): once
        k = (r["kind"], round(r["rx_freq"], 5), r["mode"], r["tone"], r["nac"], r["alpha"].lower())
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out
