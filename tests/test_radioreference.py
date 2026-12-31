"""RadioReference: each user's own login (never saved), their own frequencies, receive-only channels in every export."""
import csv
import io
import json
import re
import sys
import zipfile
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from codeplug import radioreference, repeater_db, users
from web.app import app

sys.path.insert(0, str(Path(__file__).parent))
from test_wavex import project  # noqa: E402

client = TestClient(app)
PASSWORD = "not-a-real-password-7731"


def item(kind, **fields):
    inner = "".join(_xml(k, v) for k, v in fields.items())
    return f'<item xsi:type="tns:{kind}">{inner}</item>'


def _xml(name, value):
    if isinstance(value, list):
        return (f'<{name} xsi:type="SOAP-ENC:Array" SOAP-ENC:arrayType="tns:x[{len(value)}]">'
                + "".join(value) + f"</{name}>")
    if isinstance(value, bool):
        raise TypeError
    kind = "xsd:int" if isinstance(value, int) else "xsd:decimal" if isinstance(value, float) else "xsd:string"
    return f'<{name} xsi:type="{kind}">{value}</{name}>'


def answer(method, body):
    return (f'<?xml version="1.0" encoding="utf-8"?><SOAP-ENV:Envelope '
            f'SOAP-ENV:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/" '
            f'xmlns:SOAP-ENV="http://schemas.xmlsoap.org/soap/envelope/" xmlns:xsd="http://www.w3.org/2001/XMLSchema" '
            f'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
            f'xmlns:SOAP-ENC="http://schemas.xmlsoap.org/soap/encoding/" xmlns:tns="http://api.radioreference.com/soap2">'
            f'<SOAP-ENV:Body><ns1:{method}Response xmlns:ns1="http://api.radioreference.com/soap2">{body}'
            f'</ns1:{method}Response></SOAP-ENV:Body></SOAP-ENV:Envelope>')


def freq(fid, out, mode, tone="", alpha="", tag="Fire Dispatch", enc=0, **more):
    return item("freq", fid=fid, out=out, **{"in": more.get("inp", 0.0)}, callsign=more.get("call", ""), descr=f"{alpha} desc", alpha=alpha, tone=tone,
                colorCode=more.get("cc", ""), tg=more.get("tg", ""), slot=more.get("slot", ""), mode=mode, enc=enc,
                tags=[item("tag", tagId=TAG_IDS.get(tag, 9), tagDescr=tag)], scid=11, lastUpdated="2026-01-02T00:00:00")


TAG_IDS = {"Fire Dispatch": 1, "Fire-Tac": 2, "Aircraft": 3}


ANSWERS = {
    "getCountryInfo": '<return xsi:type="tns:CountryInfo"><coid xsi:type="xsd:int">1</coid>'
        + _xml("stateList", [item("State", stid=25, stateName="Massachusetts", stateCode="MA")]) + "</return>",
    "getStateInfo": '<return xsi:type="tns:StateInfo">' + _xml("countyList", [
        item("County", ctid=1234, countyName="Hampden", countyHeader=""),
        item("County", ctid=1235, countyName="Hampshire", countyHeader="")]) + "</return>",
    "getCountyInfo": '<return xsi:type="tns:CountyInfo"><ctid xsi:type="xsd:int">1234</ctid>'
        '<countyName xsi:type="xsd:string">Hampden</countyName><lat xsi:type="xsd:decimal">42.1</lat>'
        '<lon xsi:type="xsd:decimal">-72.6</lon>'
        + _xml("cats", [item("cat", cid=1, cName="Springfield", subcats=[item("subcat", scid=11, scName="Fire",
                                                                              lat=42.1, lon=-72.59)])])
        + _xml("agencyList", [item("Agency", aid=77, aName="Westover ARB", aType=3)])
        + _xml("trsList", [item("TrsListDef", sid=500, sName="Mass Fire P25", sType=8, sFlavor=1, sVoice=1),
                           item("TrsListDef", sid=501, sName="Old Moto", sType=1, sFlavor=1, sVoice=1),
                           item("TrsListDef", sid=502, sName="Feds Secure", sType=8, sFlavor=1, sVoice=1)])
        + "</return>",
    "getSubcatFreqs": '<return xsi:type="SOAP-ENC:Array" SOAP-ENC:arrayType="tns:freq[6]">'
        + freq(1, 154.43, "FM", "100.0 PL", "SFD Disp")
        + freq(2, 155.88, "FMN", "244 DPL", "SFD Tac", tag="Fire-Tac")
        + freq(3, 460.5, "P25", "293 NAC", "SFD P25")
        + freq(4, 453.1, "P25E", "", "Secret")             # encrypted mode: out
        + freq(5, 33.5, "FM", "", "Low band")              # the radio can't receive it: out
        + freq(6, 158.9, "FM", "", "Fully enc", enc=2)     # fully encrypted: out
        + freq(7, 442.0, "DMR", "", "SFD DMR", cc="3", tg="3125", slot="2")
        + "</return>",
    "getAgencyInfo": '<return xsi:type="tns:AgencyInfo"><agencyName xsi:type="xsd:string">Westover ARB</agencyName>'
        + _xml("cats", [item("cat", cid=2, cName="Westover", subcats=[item("subcat", scid=12, scName="Tower")])])
        + "</return>",
    "getTrsType": '<return xsi:type="SOAP-ENC:Array">' + item("trsTypeDef", sType=8, sTypeDescr="Project 25 Phase I")
        + item("trsTypeDef", sType=1, sTypeDescr="Motorola Type II Smartnet") + "</return>",
    "getTrsFlavor": '<return xsi:type="SOAP-ENC:Array">' + item("trsFlavorDef", sType=8, sFlavor=1, sFlavorDescr="Phase I")
        + item("trsFlavorDef", sType=1, sFlavor=1, sFlavorDescr="Type II") + "</return>",
    "getTrsSites": '<return xsi:type="SOAP-ENC:Array">' + item(
        "TrsSite", siteId=1, sid=500, siteNumber=3, siteDescr="Mount Tom", nac="5A1", siteCtid=1234, tdma_cc=0,
        lat=42.2, lon=-72.6, siteFreqs=[item("TrsSiteFreq", lcn=1, freq=154.1, use="c", colorCode="", ch_id=""),
                                        item("TrsSiteFreq", lcn=2, freq=154.2, use="a", colorCode="", ch_id=""),
                                        item("TrsSiteFreq", lcn=3, freq=154.3, use="", colorCode="", ch_id="")]) + "</return>",
}
ANSWERS["getTrsTalkgroupCats"] = '<return xsi:type="SOAP-ENC:Array"></return>'
ANSWERS["searchStateFreq"] = '<return xsi:type="SOAP-ENC:Array"></return>'
ANSWERS["getTag"] = ('<return xsi:type="SOAP-ENC:Array">' + "".join(item("tag", tagId=i, tagDescr=n) for n, i in TAG_IDS.items())
                     + "</return>")
def talkgroup(dec, alpha, enc=0, tag="Fire Dispatch"):
    return item("Talkgroup", tgId=dec, tgDec=dec, tgAlpha=alpha, tgDescr=f"{alpha} descr", tgMode="D", enc=enc,
                tags=[item("tag", tagId=TAG_IDS.get(tag, 9), tagDescr=tag)])


TALKGROUPS = {500: [talkgroup(1201, "Fire Disp"), talkgroup(1202, "Fire Tac 2", tag="Fire-Tac"),
                    talkgroup(1299, "Arson", enc=2)],
              502: [talkgroup(7001, "Feds 1", enc=2), talkgroup(7002, "Feds 2", enc=2)]}
AGENCY_FREQS = '<return xsi:type="SOAP-ENC:Array">' + freq(20, 124.6, "AM", "", "BAF Tower", tag="Aircraft") + "</return>"


@pytest.fixture
def rr(monkeypatch):
    """Fake RadioReference: answers by SOAP method; .seen holds (method, body) of each request."""
    monkeypatch.setenv(radioreference.APPKEY_ENV, "test-app-key")
    monkeypatch.setattr(radioreference, "SPACING", 0.0)
    monkeypatch.setattr(radioreference.Session.__init__, "__defaults__", (None, 0.0, radioreference.MAX_REQUESTS))
    seen = []

    def handle(self, request):
        method = request.headers["SOAPAction"].strip('"').rsplit("#", 1)[1]
        body = request.content.decode()
        seen.append((method, body))
        if "<password" in body and "wrong" in body:
            text = ('<?xml version="1.0"?><SOAP-ENV:Envelope xmlns:SOAP-ENV="http://schemas.xmlsoap.org/soap/envelope/">'
                    '<SOAP-ENV:Body><SOAP-ENV:Fault><faultcode>AUTH</faultcode><faultstring>Invalid username or '
                    'password</faultstring></SOAP-ENV:Fault></SOAP-ENV:Body></SOAP-ENV:Envelope>')
        elif method == "getTrsTalkgroups":
            sid = int(body.split('<sid xsi:type="xsd:int">')[1].split("<")[0])
            text = answer(method, '<return xsi:type="SOAP-ENC:Array">' + "".join(TALKGROUPS.get(sid, [])) + "</return>")
        elif method == "getSubcatFreqs" and "<scid xsi:type=\"xsd:int\">12<" in body:
            text = answer(method, AGENCY_FREQS)
        else:
            text = answer(method, ANSWERS[method])
        return httpx.Response(200, text=text, request=request)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    return seen


@pytest.fixture
def two_accounts(monkeypatch):
    conn = repeater_db.get_connection()
    owner = users.owner_id(conn)
    with conn:
        conn.execute("INSERT OR IGNORE INTO users (username) VALUES ('alice')")
        alice = conn.execute("SELECT id FROM users WHERE username = 'alice'").fetchone()[0]
        conn.execute("DELETE FROM rr_freqs")
        conn.execute("DELETE FROM rr_lists")
        conn.execute("DELETE FROM downloads WHERE service = 'radioreference'")
    conn.close()

    def be(uid):
        monkeypatch.setattr(users, "for_request", lambda scope: uid)
    be(owner)
    return be, owner, alice


HAMPDEN = {"ctid": 1234, "name": "Hampden", "state": "Massachusetts"}


def download(password=PASSWORD, **more):
    return client.put("/api/fetch/radioreference", json={
        "counties": [HAMPDEN], "rr_username": "kq9i", "rr_password": password, **more})


def search():
    return client.post("/api/search-scanner", json={"locations": [{"city": "", "state": "Massachusetts"}]}).json()


def test_tones_and_modes():
    assert radioreference.tone_of("100.0 PL") == {"tone": "100.0"}
    assert radioreference.tone_of("244 DPL") == {"tone": "D244N"}
    assert radioreference.tone_of("293 NAC") == {"nac": "293"} == radioreference.tone_of("NAC 293")
    assert radioreference.tone_of("RAN 1") == {"ran": 1}
    assert radioreference.tone_of("CSQ") == {}
    assert [radioreference.kind_of(m) for m in ("FM", "FMN", "AM", "P25", "P25E", "DE", "DMR", "NXDN", "Telm")] == \
        ["FM", "FMN", "AM", "P25", "", "", "DMR", "NXDN", ""]


def test_no_app_key_no_download(rr, two_accounts, monkeypatch):
    monkeypatch.delenv(radioreference.APPKEY_ENV)
    assert client.get("/api/radioreference/status").json()["configured"] is False
    r = download()
    assert r.status_code == 200 and "no RadioReference application key" in r.json()["messages"][0]["text"]
    assert rr == []


def test_counties_are_asked_with_the_users_login(rr, two_accounts):
    r = client.post("/api/radioreference/counties", json={"username": "kq9i", "password": PASSWORD,
                                                          "states": ["Massachusetts"]})
    assert r.status_code == 200
    assert r.json()["counties"] == [{"ctid": 1234, "name": "Hampden", "state": "Massachusetts", "stid": 25},
                                    {"ctid": 1235, "name": "Hampshire", "state": "Massachusetts", "stid": 25}]
    method, body = rr[0]
    assert method == "getCountryInfo" and "<appKey" in body and "test-app-key" in body and PASSWORD in body
    assert all(PASSWORD not in json.dumps(x) for x in r.json()["counties"])


def test_a_refused_login_says_so(rr, two_accounts):
    r = download(password="wrong")
    text = r.json()["messages"][0]["text"]
    assert r.json()["messages"][0]["error"] and "Invalid username or password" in text and "Premium" in text


def test_download_keeps_what_the_radio_can_receive_privately_and_never_the_password(rr, two_accounts, tmp_path):
    be, owner, alice = two_accounts
    r = download(rr_trunked=True)
    msg = r.json()["messages"][0]
    assert not msg["error"] and "Only you see them" in msg["text"]
    rows = search()["frequencies"]
    got = {(f["alpha"], f["mode"], f["kind"]) for f in rows}
    assert ("SFD Disp", "FM", "conv") in got and ("SFD Tac", "FMN", "conv") in got and ("SFD P25", "P25", "conv") in got
    assert ("SFD DMR", "DMR", "conv") in got and ("BAF Tower", "AM", "conv") in got      # an agency's, the air band
    assert not {"Secret", "Low band", "Fully enc"} & {f["alpha"] for f in rows}
    trunk = [f for f in rows if f["kind"] == "trunk"]
    assert sorted(f["rx_freq"] for f in trunk) == [154.1, 154.2]                         # control + alternate only
    assert all(f["mode"] == "P25" and f["nac"] == "5A1" for f in trunk)                   # not the Motorola system
    p25 = next(f for f in rows if f["alpha"] == "SFD P25")
    assert p25["nac"] == "293" and next(f for f in rows if f["alpha"] == "SFD Tac")["tone"] == "D244N"
    # the password is nowhere in the database
    conn = repeater_db.get_connection()
    try:
        dump = "\n".join(conn.iterdump())
    finally:
        conn.close()
    assert PASSWORD not in dump and "test-app-key" not in dump
    be(alice)                                   # another account sees none of it
    assert search()["frequencies"] == []
    be(owner)
    conn = repeater_db.get_connection()          # deleted after 24 hours
    with conn:
        conn.execute("UPDATE rr_freqs SET imported_at = datetime('now', '-25 hours')")
    conn.close()
    conn = repeater_db.get_connection()
    conn.close()
    assert search()["frequencies"] == []


def scanner_rows():
    keep = ("county", "state", "source", "category", "subcategory", "kind", "rx_freq", "mode", "tone", "nac", "ran",
            "alpha", "descr", "tags", "color_code", "tg", "slot", "system", "sid")
    return [{k: f[k] for k in keep} for f in search()["frequencies"]]


def generate(scanner, **more):
    return client.post("/api/generate", json={
        "dmr_id": 3179879, "callsign": "KQ9I", "city": "", "state": "Massachusetts",
        "locations": [{"city": "", "state": "Massachusetts"}], "networks": [], "selected_repeaters": [],
        "hotspot_tg_ids": [], "selected_scanner": scanner, **more})


def test_factory_export_is_receive_only_fm_and_dmr(rr, two_accounts):
    download(rr_trunked=True)
    scanner = scanner_rows()
    r = generate(scanner)
    assert r.status_code == 400 and "receive only" in r.json()["detail"]
    r = generate(scanner, scanner_listen_only=True)
    assert r.status_code == 200
    z = zipfile.ZipFile(io.BytesIO(r.content))
    channels = list(csv.DictReader(io.StringIO(z.read(next(n for n in z.namelist() if n.endswith("channels.csv"))).decode())))
    mine = {c["Channel Name"]: c for c in channels if c["Channel Name"].startswith(("SFD", "BAF"))}
    assert set(mine) == {"SFD Disp", "SFD Tac", "SFD DMR"}                     # P25, AM, trunked: WaveX only
    assert all(c["Forbid TX"] == "1" for c in mine.values())
    assert mine["SFD Tac"]["Band Width"] == "12.5KHz" and mine["SFD Disp"]["CTC/DCS Decode"] == "100.0"
    zones = z.read(next(n for n in z.namelist() if n.endswith("zones.csv"))).decode()
    assert "Hampden Fire" in zones
    readme = next(z.read(n).decode() for n in z.namelist() if n.lower().startswith("readme"))
    assert "receive-only channels" in readme and "WaveX can" in readme and "RadioReference.com Database" in readme


def test_wavex_takes_p25_air_band_and_trunked_control_channels(rr, two_accounts):
    download(rr_trunked=True)
    r = generate(scanner_rows(), scanner_listen_only=True, firmware="wavex", wavex_project=project())
    assert r.status_code == 200, r.text
    proj = json.loads(zipfile.ZipFile(io.BytesIO(r.content)).read("wavex_project.json"))
    recs = {rec["name"]: rec for rec in proj["records"]}
    assert all(recs[n]["tx"] == 0 for n in recs if n.startswith(("SFD", "BAF", "Mass")))   # receive only
    assert recs["SFD P25"]["mode"] == 3 and recs["SFD P25"]["rxTone"] == 0x8000 | 0x293
    assert recs["BAF Tower"]["mode"] == 100                                     # AM
    assert recs["SFD Tac"]["wide"] is False and recs["SFD DMR"]["cc"] == 3 and recs["SFD DMR"]["ts"] == 2
    zones = {z["name"] for z in proj["zones"]}
    assert {"Hampden Fire", "Hampden Air", "Mass Fire P2 TRS"} <= zones


def test_radiofoundry_channels_are_receive_only(rr, two_accounts):
    download()
    r = generate(scanner_rows(), scanner_listen_only=True, firmware="radiofoundry")
    assert r.status_code == 200, r.text
    z = zipfile.ZipFile(io.BytesIO(r.content))
    yaml_text = z.read(next(n for n in z.namelist() if n.endswith((".yaml", ".yml")))).decode()
    block = yaml_text.split("name: \"SFD Disp\"", 1)[1].split("  - ", 1)[0]
    assert "rxOnly: true" in block and "bandwidth: Wide" in block
    assert "SFD P25" not in yaml_text                     # P25 from RadioReference: WaveX only


class _Stub:
    """A Session answering from a dict of method -> Python value, counting calls."""
    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def call(self, method, **params):
        self.calls.append((method, params))
        value = self.answers[method]
        return value(params) if callable(value) else value


def test_items_without_an_array_type_are_a_list():
    import xml.etree.ElementTree as ET
    el = ET.fromstring('<tags><item><tagId>3</tagId><tagDescr>Law Dispatch</tagDescr></item></tags>')
    assert radioreference._value(el) == [{"tagId": "3", "tagDescr": "Law Dispatch"}]


def test_tags_given_by_number_are_named_with_one_lookup():
    s = _Stub({"getTag": [{"tagId": 3, "tagDescr": "Law Dispatch"}, {"tagId": 8, "tagDescr": "Fire-Tac"}]})
    cache = {}
    assert radioreference._tag_text(s, [{"tagId": 3, "tagDescr": ""}, {"tagId": 8}], cache) == "Law Dispatch, Fire-Tac"
    assert radioreference._tag_text(s, {"tagId": 8, "tagDescr": ""}, cache) == "Fire-Tac"     # one tag on its own
    assert radioreference._tag_text(s, {"item": {"tagId": 3, "tagDescr": "Law Dispatch"}}, cache) == "Law Dispatch"
    assert [m for m, _ in s.calls] == ["getTag"]


def test_a_refused_tag_lookup_leaves_the_tags_out():
    class Refuses(_Stub):
        def call(self, method, **params):
            raise radioreference.RRError("no")
    assert radioreference._tag_text(Refuses({}), [{"tagId": 3}], {}) == ""


def test_statewide_reads_the_states_own_agencies():
    agency = {"agencyName": "State Police", "cats": [{"cName": "State Police", "subcats": [{"scid": 90, "scName": "Troop B"}]}]}
    s = _Stub({
        "getCountyInfo": {"countyName": "Statewide", "cats": [], "agencyList": [], "trsList": []},
        "getCountryInfo": {"stateList": [{"stid": 25, "stateName": "Massachusetts"}]},
        "getStateInfo": {"agencyList": [{"aid": 5, "aName": "State Police"}], "trsList": []},
        "getAgencyInfo": agency,
        "getSubcatFreqs": [{"fid": 1, "out": 155.73, "mode": "FMN", "tone": "", "alpha": "MSP B",
                            "tags": [{"tagId": 3, "tagDescr": "Law Dispatch"}]}],
    })
    rows = radioreference.county_rows(s, {"ctid": 999, "name": "Statewide", "state": "Massachusetts"},
                                      agencies=False, trunked=False)
    assert [(r["source"], r["alpha"], r["tags"]) for r in rows] == [("State Police", "MSP B", "Law Dispatch")]



def test_counties_come_with_the_tags_to_pick(rr, two_accounts):
    r = client.post("/api/radioreference/counties", json={"username": "kq9i", "password": PASSWORD, "states": ["Massachusetts"]})
    assert r.status_code == 200, r.text
    assert r.json()["tags"] == [{"id": 3, "name": "Aircraft"}, {"id": 1, "name": "Fire Dispatch"}, {"id": 2, "name": "Fire-Tac"}]


def test_picked_tags_keep_only_those_frequencies(rr, two_accounts):
    r = download(rr_tags=[2], rr_agencies=False)
    assert r.status_code == 200, r.text
    conn = repeater_db.get_connection()
    assert [row[0] for row in conn.execute("SELECT alpha FROM rr_freqs")] == ["SFD Tac"]
    conn.close()


def test_tags_are_asked_tag_by_tag_when_that_takes_fewer_requests():
    subcats = [{"scid": n, "scName": f"Sub {n}", "lat": 42.0 + n / 100, "lon": -72.0} for n in (11, 12, 13)]
    s = _Stub({
        "getCountyInfo": {"countyName": "Hampden", "cats": [{"cName": "Springfield", "subcats": subcats}],
                          "agencyList": [{"aid": 7, "aName": "Airport"}]},
        "getCountyFreqsByTag": lambda p: [{"fid": 1, "out": 154.43, "mode": "FM", "alpha": "SFD Disp", "scid": 12,
                                           "tags": [{"tagId": p["tag"], "tagDescr": "Fire Dispatch"}]}],
        "getAgencyInfo": {"agencyName": "Airport", "cats": [{"cName": "Airport", "subcats": [{"scid": 40, "scName": "Ops"}]}]},
        "getSubcatFreqs": [{"fid": 2, "out": 151.1, "mode": "FMN", "alpha": "Ops", "tags": [{"tagId": 8, "tagDescr": "Business"}]},
                           {"fid": 3, "out": 151.2, "mode": "FMN", "alpha": "ARFF", "tags": [{"tagId": 1, "tagDescr": "Fire Dispatch"}]}],
    })
    rows = radioreference.county_rows(s, HAMPDEN, agencies=True, trunked=False, tags=[1], repeaters=False)
    assert [m for m, _ in s.calls] == ["getCountyInfo", "getCountyFreqsByTag", "getAgencyInfo", "getSubcatFreqs"]
    assert [(r["alpha"], r["subcategory"], r["lat"]) for r in rows] == [("SFD Disp", "Sub 12", 42.12), ("ARFF", "Ops", None)]



def test_agency_frequencies_in_the_countys_tag_answer_are_named_by_their_agency():
    subcats = [{"scid": n, "scName": f"Sub {n}"} for n in (11, 12, 13)]
    s = _Stub({
        "getCountyInfo": {"countyName": "Worcester", "lat": 42.3, "lon": -71.8,
                          "cats": [{"cName": "Worcester", "subcats": subcats}],
                          "agencyList": [{"aid": 9, "aName": "Private Ambulance Service"}]},
        "getCountyFreqsByTag": [{"fid": 1, "out": 155.34, "mode": "FMN", "alpha": "MedstarWorc", "scid": 77,
                                 "tags": [{"tagId": 5, "tagDescr": "EMS Dispatch"}]},
                                {"fid": 2, "out": 155.40, "mode": "FMN", "alpha": "Nowhere", "scid": 99,
                                 "tags": [{"tagId": 5, "tagDescr": "EMS Dispatch"}]}],
        "getAgencyInfo": {"agencyName": "Private Ambulance Service", "lat": 42.27, "lon": -71.79,
                          "cats": [{"cName": "Medstar", "subcats": [{"scid": 77, "scName": "Worcester Ops"}]}]},
        "getSubcatFreqs": [],
    })
    rows = radioreference.county_rows(s, {"ctid": 1, "name": "Worcester", "state": "Massachusetts"},
                                      agencies=True, trunked=False, tags=[5], repeaters=False)
    got = {r["alpha"]: (r["source"], r["category"], r["subcategory"], r["lat"]) for r in rows}
    assert got == {"MedstarWorc": ("Private Ambulance Service", "Medstar", "Worcester Ops", 42.27),
                   "Nowhere": ("Worcester", "", "", 42.3)}
    assert all("_scid" not in r for r in rows)



def test_trunked_systems_bring_their_talkgroups_and_fully_encrypted_ones_are_left_out(rr, two_accounts, capsys):
    r = download(rr_trunked=True)
    log = capsys.readouterr().out   # the server's log keeps what the page was told
    assert "radioreference: started for Hampden, Massachusetts" in log and "finished in" in log
    assert "Feds Secure (every talkgroup is encrypted)" in log and PASSWORD not in log
    text = r.json()["messages"][0]["text"]
    assert "Feds Secure (every talkgroup is encrypted)" in text and "[Server log" not in text
    conn = repeater_db.get_connection()   # the server keeps the message, so what was left out can be read later
    kept = conn.execute("SELECT state, ok, message FROM downloads WHERE service = 'radioreference'").fetchall()
    conn.close()
    assert [(st, ok) for st, ok, _ in kept] == [(text.split(":")[0], 1)]
    assert kept[0][2].startswith(text.split(": ", 1)[1]) and "Feds Secure (every" in kept[0][2]
    assert re.search(r"\[Server log: \d+ requests to RadioReference, \d+ answers from stored lists, \d+ s", kept[0][2])
    found = search()["frequencies"]
    trunk = [f for f in found if f["kind"] == "trunk"]
    assert trunk and {f["category"] for f in trunk} == {"Mass Fire P25"} and all(f["tg_count"] == 2 for f in trunk)
    assert all(f["sid"] == 500 for f in trunk)
    asked = [m for m, b in rr if '<sid xsi:type="xsd:int">502<' in b]
    assert asked.index("getTrsSites") < asked.index("getTrsTalkgroups")     # sites first: out-of-band costs less

    g = generate(scanner_rows(), scanner_listen_only=True, firmware="wavex", wavex_project=project())
    assert g.status_code == 200, g.text
    proj = json.loads(zipfile.ZipFile(io.BytesIO(g.content)).read("wavex_project.json"))
    p25 = {t["number"]: t["name"] for t in proj["talkgroupNames"] if t["type"] == "P25"}
    assert p25[1201] == "Fire Disp" and p25[1202] == "Fire Tac 2" and 1299 not in p25      # Arson: encrypted


def test_picked_tags_also_pick_a_systems_talkgroups(rr, two_accounts):
    download(rr_trunked=True, rr_tags=[2], rr_agencies=False)
    conn = repeater_db.get_connection()
    tgs = {row[0] for row in conn.execute("SELECT talkgroups FROM rr_freqs WHERE kind = 'trunk'")}
    conn.close()
    assert tgs == {'[[1202,"Fire Tac 2",0]]'}


HAM_FREQS = (freq(30, 146.94, "FM", "100.0 PL", "W1ABC Rptr", tag="Ham", inp=146.34, call="W1ABC")
             + freq(31, 442.05, "DMR", "", "W1XYZ DMR", tag="Ham", inp=447.05, call="W1XYZ", cc="1", tg="3125", slot="2")
             + freq(32, 147.06, "P25", "293 NAC", "W1P25", tag="Ham", inp=147.66, call="W1PQR")
             + freq(33, 462.675, "FMN", "141.3 PL", "Hampden GMRS", tag="Business", inp=467.675)
             + freq(34, 146.52, "FM", "", "Calling", tag="Ham"))      # simplex: stays a scanner frequency


def test_ham_and_gmrs_repeaters_join_the_repeater_lists(rr, two_accounts, monkeypatch):
    base = ANSWERS["getSubcatFreqs"]
    monkeypatch.setitem(ANSWERS, "getSubcatFreqs", base[:-len("</return>")] + HAM_FREQS + "</return>")
    text = download().json()["messages"][0]["text"]
    assert "1 GMRS repeater," in text and "3 ham repeaters" in text
    where = {"locations": [{"city": "", "state": "Massachusetts"}]}
    analog = [a for a in client.post("/api/search-analog", json=where).json()["repeaters"] if a["listed_by"] == "RadioReference"]
    assert [(a["callsign"], a["rx_freq"], a["tx_freq"], a["ctcss_encode"], a["county_name"]) for a in analog] == \
        [("W1ABC", 146.94, 146.34, "100.0", "Hampden")]
    dmr = [d for d in client.post("/api/search-repeaters", json=where).json()["repeaters"] if d["callsign"] == "W1XYZ"]
    assert len(dmr) == 1 and dmr[0]["listed_by"] == "RadioReference" and dmr[0]["color_code"] == 1 and dmr[0]["selected"]
    other = client.post("/api/search-digital", json=where).json()["repeaters"]
    assert [(o["mode"], o["callsign"], o["settings"].get("nac"), o["listed_by"]) for o in other] == \
        [("P25", "W1PQR", "293", ["RadioReference"])]
    gmrs = client.post("/api/search-gmrs", json=where).json()
    assert [(g["rx_freq"], g["tx_freq"], g["tx_tone"]) for g in gmrs["repeaters"] if g["access"] == "RadioReference"] == \
        [(462.675, 467.675, "141.3")] and gmrs["missing_states"] == []
    g = generate([], selected_repeaters=[dmr[0]["key"]])
    assert g.status_code == 200, g.text
    channels = zipfile.ZipFile(io.BytesIO(g.content)).read("channels.csv").decode()
    assert "442.05" in channels and "447.05" in channels
    scanner = {f["alpha"] for f in search()["frequencies"]}
    assert "Calling" in scanner and not scanner & {"W1ABC Rptr", "W1XYZ DMR", "W1P25", "Hampden GMRS"}

    # someone else sees none of it
    two_accounts[0](two_accounts[2])
    assert not [a for a in client.post("/api/search-analog", json=where).json()["repeaters"] if a["listed_by"]]
    assert not [g for g in client.post("/api/search-gmrs", json=where).json()["repeaters"] if g["access"] == "RadioReference"]



def test_a_wide_area_systems_far_away_talkgroups_are_left_out():
    near, far = {"tgCid": 1, "tgCname": "Westover ARB", "lat": 42.19, "lon": -72.53}, \
                {"tgCid": 2, "tgCname": "Tyndall AFB", "lat": 30.07, "lon": -85.58}
    named = {"tgCid": 3, "tgCname": "Hampden County Interop", "lat": 0, "lon": 0}
    other = {"tgCid": 4, "tgCname": "Nationwide", "lat": 0, "lon": 0}
    s = _Stub({"getTrsTalkgroups": [{"tgDec": 13000, "tgAlpha": "WARB FireDsp", "tgCid": 1, "enc": 0},
                                    {"tgDec": 14000, "tgAlpha": "TAFB FIRE", "tgCid": 2, "enc": 0},
                                    {"tgDec": 15000, "tgAlpha": "HC Interop", "tgCid": 3, "enc": 0},
                                    {"tgDec": 16000, "tgAlpha": "Nation 1", "tgCid": 4, "enc": 0}],
               "getTrsTalkgroupCats": [near, far, named, other]})
    cache = {}
    tgs, why = radioreference._talkgroups(s, {"sid": 9, "sName": "USAF"}, cache, None, (42.1, -72.6), "Hampden")
    assert (tgs, why) == ([[13000, "WARB FireDsp", 0], [15000, "HC Interop", 0]], "")
    assert cache["far"] == ["USAF: 2 talkgroups more than 50 miles away"]

    s.answers["getTrsTalkgroupCats"] = [near, named]          # a local system: every talkgroup
    tgs, _ = radioreference._talkgroups(s, {"sid": 10, "sName": "Local"}, {}, None, (42.1, -72.6), "Hampden")
    assert len(tgs) == 4

    s.answers["getTrsTalkgroupCats"] = [far, other]            # nothing near this county: the system is left out
    assert radioreference._talkgroups(s, {"sid": 11, "sName": "Far"}, {}, None, (42.1, -72.6), "Hampden") == \
        ([], "no talkgroups within 50 miles")


def test_tag_picks_still_bring_the_countys_ham_and_gmrs_repeaters():
    subcats = [{"scid": n, "scName": f"Sub {n}"} for n in (11, 12, 13)]
    ham = {"fid": 30, "out": 146.94, "in": 146.34, "mode": "FM", "alpha": "W1ABC", "callsign": "W1ABC", "scid": 12,
           "tone": "100.0 PL", "tags": [{"tagId": 40, "tagDescr": "Ham"}]}
    simplex = {**ham, "fid": 31, "out": 146.52, "in": 0, "alpha": "Calling"}
    gmrs_here = {"out": 462.675, "in": 467.675, "mode": "FMN", "alpha": "Hampden GMRS", "ctid": 1234, "scid": 11,
                 "tone": "141.3 PL", "tags": [{"tagId": 8, "tagDescr": "Business"}]}
    gmrs_there = {**gmrs_here, "alpha": "Boston GMRS", "ctid": 9999}
    s = _Stub({
        "getCountyInfo": {"countyName": "Hampden", "lat": 42.1, "lon": -72.6, "cats": [{"cName": "Springfield", "subcats": subcats}]},
        "getCountyFreqsByTag": lambda p: [ham, simplex] if p["tag"] == 40 else [],
        "getTag": [{"tagId": 1, "tagDescr": "Fire Dispatch"}, {"tagId": 40, "tagDescr": "Ham"}],
        "getCountryInfo": {"stateList": [{"stid": 25, "stateName": "Massachusetts"}]},
        "searchStateFreq": lambda p: [gmrs_here, gmrs_there] if abs(p["freq"] - 462.675) < 0.001 else [],
    })
    rows = radioreference.county_rows(s, HAMPDEN, agencies=False, trunked=False, tags=[1])
    assert sorted((r["alpha"], radioreference.repeater_kind(r)) for r in rows) == [("Hampden GMRS", "gmrs"), ("W1ABC", "ham")]
    assert [m for m, _ in s.calls].count("searchStateFreq") == 8
    rows = radioreference.county_rows(s, HAMPDEN, agencies=False, trunked=False, tags=[1])   # same download, next county
    assert [m for m, _ in s.calls].count("searchStateFreq") == 8                           # the state was asked once
    s.calls.clear()
    assert radioreference.county_rows(s, HAMPDEN, agencies=False, trunked=False, tags=[1], repeaters=False) == []
    assert "searchStateFreq" not in [m for m, _ in s.calls]


def test_county_and_tag_lists_are_stored_and_asked_for_once(rr, two_accounts):
    login = {"username": "kq9i", "password": PASSWORD, "states": ["Massachusetts"]}
    r = client.post("/api/radioreference/counties", json={**login, "username": "", "password": ""})
    assert r.status_code == 400 and "username and password" in r.json()["detail"]      # never asked: a login is needed
    first = client.post("/api/radioreference/counties", json=login).json()
    assert [c["name"] for c in first["counties"]] == ["Hampden", "Hampshire"] and first["tags"]
    assert first["counties"][0]["stid"] == 25
    asked = len(rr)
    two_accounts[0](two_accounts[2])                      # anyone, without a login: what is stored, no request
    again = client.post("/api/radioreference/counties", json={"states": ["Massachusetts"]}).json()
    assert again["counties"] == first["counties"] and again["tags"] == first["tags"] and len(rr) == asked
    mixed = client.post("/api/radioreference/counties", json={"states": ["Massachusetts", "Vermont"]}).json()
    assert mixed["missing_states"] == ["Vermont"] and len(mixed["counties"]) == 2

    conn = repeater_db.get_connection()                   # 180 days later: asked again, when a login comes
    with conn:
        conn.execute("UPDATE rr_lists SET saved_at = saved_at - ?", (repeater_db.RR_LIST_DAYS * 86400 + 60,))
    conn.close()
    assert client.post("/api/radioreference/counties", json={"states": ["Massachusetts"]}).json()["counties"]
    assert len(rr) == asked                               # stale, but no login: still answered from what is stored
    client.post("/api/radioreference/counties", json=login)
    assert len(rr) > asked


def test_a_second_download_reuses_the_structure_but_asks_for_frequencies_again(rr, two_accounts):
    download(rr_trunked=True)
    first = [m for m, _ in rr]
    assert {"getCountyInfo", "getAgencyInfo", "getTrsType", "getTrsTalkgroupCats"} <= set(first)
    rr.clear()
    two_accounts[0](two_accounts[2])                     # another account: the structure is the same for everyone
    download(rr_trunked=True)
    again = [m for m, _ in rr]
    assert not {"getCountyInfo", "getAgencyInfo", "getTrsType", "getTrsTalkgroupCats"} & set(again)
    assert {"getSubcatFreqs", "getTrsTalkgroups", "getTrsSites"} <= set(again)    # frequencies: always fresh
    assert len(again) < len(first)

    conn = repeater_db.get_connection()                  # 30 days later: asked again
    with conn:
        conn.execute("UPDATE rr_lists SET saved_at = saved_at - ? WHERE name LIKE 'structure:%'",
                     (repeater_db.STRUCTURE_DAYS * 86400 + 60,))
    conn.close()
    rr.clear()
    download(rr_trunked=True)
    assert "getCountyInfo" in [m for m, _ in rr]



def test_the_flavor_decides_dmr_tier_iii_and_p25_phase_ii_and_far_bands_cost_no_talkgroup_requests():
    site = lambda mhz: [{"siteNumber": 1, "siteCtid": 1234, "tdma_cc": 0, "nac": "293",
                         "siteFreqs": [{"freq": mhz, "use": "c", "colorCode": "1"}]}]
    sites = {1: site(452.1), 2: site(452.2), 3: site(452.3), 4: site(851.0125), 5: site(453.4)}
    s = _Stub({"getTrsType": [{"sType": 8, "sTypeDescr": "Project 25"}, {"sType": 12, "sTypeDescr": "DMR"}],
               "getTrsFlavor": [{"sType": 8, "sFlavor": 20, "sFlavorDescr": "Phase I"},
                                {"sType": 8, "sFlavor": 33, "sFlavorDescr": "Phase II"},
                                {"sType": 12, "sFlavor": 49, "sFlavorDescr": "Tier III"},
                                {"sType": 12, "sFlavor": 32, "sFlavorDescr": "Connect Plus"},
                                {"sType": 12, "sFlavor": 46, "sFlavorDescr": "Tier 3 Capacity Max"},
                                {"sType": 12, "sFlavor": 38, "sFlavorDescr": "Tier 3 Standard"}],
               "getTrsSites": lambda p: sites[p["sid"]],
               "getTrsTalkgroupCats": [],
               "getTrsTalkgroups": [{"tgDec": 100, "tgAlpha": "Dispatch", "enc": 0}]})
    where, cache = {"county": "Hampden", "state": "Massachusetts"}, {}
    rows = lambda sid, stype, flavor: radioreference._trunk_rows(
        s, {"sid": sid, "sName": f"System {sid}", "sType": stype, "sFlavor": flavor}, 1234, where, cache)
    dmr = rows(1, 12, 49)
    assert [(r["mode"], r["rx_freq"], r["system"]) for r in dmr] == [("DMR", 452.1, "DMR Tier III")]
    assert rows(2, 12, 32) == []
    s.answers["getTrsTalkgroups"] = [{"tgDec": 100, "tgAlpha": "Dispatch", "enc": 0, "tgMode": "T"}]
    assert rows(3, 8, 33) == []                           # Phase II with only TDMA talkgroups
    s.answers["getTrsTalkgroups"] = [{"tgDec": 100, "tgAlpha": "Dispatch", "enc": 0}]
    s.calls.clear()
    assert rows(4, 8, 20) == []                           # 800 MHz: no talkgroups asked for
    assert [m for m, _ in s.calls] == ["getTrsSites"]
    assert [r["mode"] for r in rows(5, 8, 20)] == ["P25"]
    assert cache["left_out"] == ["System 2 (Connect Plus: WaveX follows DMR Tier III only)",
                                 "System 3 (P25 Phase II, every talkgroup TDMA: WaveX hears Phase I only)",
                                 "System 4 (control channels on 800 MHz: outside the radio's bands)"]
    assert [m for m, _ in s.calls].count("getTrsFlavor") == 0   # asked once, at the first system



def test_a_phase_ii_system_keeps_its_phase_i_talkgroups_and_capacity_max_is_left_out():
    site = [{"siteNumber": 1, "siteCtid": 1234, "tdma_cc": 0, "nac": "1A3",
             "siteFreqs": [{"freq": 453.7375, "use": "c", "colorCode": ""}]}]
    s = _Stub({"getTrsType": [{"sType": 8, "sTypeDescr": "Project 25"}, {"sType": 12, "sTypeDescr": "DMR"}],
               "getTrsFlavor": [{"sType": 8, "sFlavor": 33, "sFlavorDescr": "Phase II"},
                                {"sType": 12, "sFlavor": 46, "sFlavorDescr": "Tier 3 Capacity Max"},
                                {"sType": 12, "sFlavor": 49, "sFlavorDescr": "Tier 3 Non-Standard"}],
               "getTrsSites": site, "getTrsTalkgroupCats": [],
               "getTrsTalkgroups": [{"tgDec": 1, "tgAlpha": "Regional PD", "enc": 0, "tgMode": "D"},
                                    {"tgDec": 2, "tgAlpha": "Chicopee PD", "enc": 0, "tgMode": "T"},
                                    {"tgDec": 3, "tgAlpha": "Regional FD", "enc": 0, "tgMode": "TE"},
                                    {"tgDec": 4, "tgAlpha": "Ops", "enc": 1, "tgMode": "DE"}]})
    cache = {}
    rows = radioreference._trunk_rows(s, {"sid": 1, "sName": "WestComm", "sType": 8, "sFlavor": 33}, 1234,
                                      {"county": "Hampden", "state": "Massachusetts"}, cache)
    assert [(r["mode"], r["system"]) for r in rows] == [("P25", "Project 25 Phase II")]
    assert json.loads(rows[0]["talkgroups"]) == [[1, "Regional PD", 0], [4, "Ops", 1]]
    assert cache["tdma"] == ["WestComm: 2"] and cache["tg_modes"] == {"D", "T", "TE", "DE"}
    assert radioreference._trunk_rows(s, {"sid": 2, "sName": "Cap Max", "sType": 12, "sFlavor": 46}, 1234, {}, cache) == []
    assert cache["left_out"] == ["Cap Max (Tier 3 Capacity Max: WaveX follows DMR Tier III only)"]
    assert radioreference._trunk_rows(s, {"sid": 3, "sName": "ICE T3", "sType": 12, "sFlavor": 49}, 1234, {}, cache)


def test_messages_name_systems_in_full_and_say_what_was_left_out():
    s = _Stub({"getTrsType": [{"sType": 1, "sTypeDescr": "Motorola Type II Smartnet"},
                              {"sType": 8, "sTypeDescr": "Project 25"}],
               "getTrsFlavor": [{"sType": 8, "sFlavor": 33, "sFlavorDescr": "Phase II"}],
               "getTrsSites": [{"siteNumber": 1, "siteCtid": 1, "tdma_cc": 0,
                                "siteFreqs": [{"freq": 851.2375, "use": "c"}]}]})
    cache = {}
    long = "Commonwealth of Massachusetts Interoperable Radio System  -  Bristol County 5"
    assert radioreference._trunk_rows(s, {"sid": 1, "sName": "State Police", "sType": 1}, 1, {}, cache) == []
    assert radioreference._trunk_rows(s, {"sid": 2, "sName": long, "sType": 8, "sFlavor": 33}, 1, {}, cache) == []
    assert cache["left_out"] == [
        "State Police (Motorola Type II Smartnet: WaveX follows P25 and DMR Tier III)",
        "Commonwealth of Massachusetts Interoperable Radio System - Bristol County 5 (control channels on 800 MHz: "
        "outside the radio's bands)"]
    for f in ({"out": 851.0, "mode": "FM"}, {"out": 852.0, "mode": "FM"}, {"out": 155.1, "mode": "FM", "enc": 2},
              {"out": 155.2, "mode": "DE"}, {"out": 155.3, "mode": "FM"}):
        radioreference._freq_row(s, f, {}, cache)
    assert cache["skipped"] == {"outside the radio's bands (800 MHz)": 2, "encrypted": 1, "mode DE": 1}


def test_a_dmr_control_channel_gets_its_systems_first_talk_group(rr, two_accounts):
    download(rr_trunked=True)
    conn = repeater_db.get_connection()   # the same system as a DMR Tier III one, for this test
    with conn:
        conn.execute("UPDATE rr_freqs SET mode = 'DMR', talkgroups = ? WHERE kind = 'trunk'",
                     (json.dumps([[0, "Zero", 0], [7101, "Cataldo Ops", 0], [7102, "Dispatch", 0]]),))
    conn.close()
    rows = [{**r, "mode": "DMR", "tg": ""} for r in scanner_rows() if r["kind"] == "trunk"]
    g = generate(rows, scanner_listen_only=True, firmware="wavex", wavex_project=project())
    assert g.status_code == 200, g.text
    proj = json.loads(zipfile.ZipFile(io.BytesIO(g.content)).read("wavex_project.json"))
    trs = [z for z in proj["zones"] if z["name"].endswith("TRS")][0]
    assert {proj["records"][m]["tg"] for m in trs["members"]} == {7101}     # not 0: WaveX would call 9


def test_a_repeater_listed_under_another_callsign_with_the_same_output_and_tone_is_not_added_twice():
    from web.app import _same_listed
    listed = [(146.655, "N1ZUZ", "74.4"), (147.0, "W1AW", "None")]
    assert _same_listed(146.655, "N1KJB", "74.4", listed)          # owner and trustee: one machine
    assert not _same_listed(146.655, "N1KJB", "100.0", listed)     # another tone: another repeater
    assert not _same_listed(147.0, "K1ABC", "None", listed)        # no tone and other callsigns: can't tell
    assert _same_listed(147.0, "", "None", listed) and _same_listed(147.0, "w1aw", "123.0", listed)
