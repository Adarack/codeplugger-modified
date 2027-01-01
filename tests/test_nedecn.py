"""NEDECN's repeater sheet and pages. The samples are made up, in NEDECN's two page layouts."""

import pytest

from codeplug import nedecn
from codeplug.models import Repeater, Talkgroup

LINES_PAGE = """<div class="entry-content"><p><strong>Callsign: K1AAA<br>Frequency: 449.87500<br>Offset: -5.000<br>
ColorCode: 1</strong></p><p>NEDECN</p>
<p>Time Slot #1 &#8211; Group Call 759 = SKYWARN<br>Time Slot #1 &#8211; Group Call 3 = North America*<br>
Time Slot #2 - Group Call 8802* = NETAC2*<br>Time Slot #2 - Group Call 3181= New England (Mon. 8 PM Net)</p>
<p><strong>Callsign: K1AAA<br>Frequency: 145.26000<br>Offset: -0.600<br>ColorCode: 5</strong></p>
<p>Time Slot #2 &#8211; Group Call 9 = Local Site</p></div>"""

TABLE_PAGE = """<p>The 441.350 repeater sits atop a mountain.</p><table><tbody>
<tr><td><strong>Callsign</strong></td><td>KB1BBB</td></tr><tr><td><strong>Frequency</strong></td><td>441.350 MHz</td></tr>
<tr><td><strong>Offset</strong></td><td>+5.00 MHz</td></tr><tr><td><strong>Color Code</strong></td><td>7</td></tr>
</tbody></table><h3>Timeslot 1 Talkgroups</h3><table><tbody>
<tr><td><strong>Talkgroup ID</strong></td><td><strong>Link Status</strong></td><td><strong>Description</strong></td></tr>
<tr><td>759</td><td>Full-Time</td><td>SKYWARN</td></tr><tr><td>3</td><td>PTT</td><td>North America</td></tr></tbody></table>
<h3>Timeslot 2 Talkgroups</h3><table><tbody><tr><td>3150</td><td>Full-time</td><td>Vermont Statewide</td></tr>
<tr><td></td><td></td><td></td></tr></tbody></table>"""

SHEET = """STATE,SITE NAME,TOWN/CITY,LATITUDE (DECIMAL),LONGITUDE (DECIMAL),RPTR TX,RPTR RX,RX OFFSET,COLOR,CALLSIGN,Repeater Page,,Comments
CT,SITE,COVENTRY,41.78,-72.31,449.875,444.875,-5,1,K1AAA,https://nedecn.org/home/repeaters/a/,,
CT,SITE,COVENTRY,41.78,-72.31,145.26,144.66,-0.6,5,K1AAA,https://nedecn.org/home/repeaters/a/,,
VT,MTN,MANCHESTER,43.16,-73.11,441.35,446.35,5,7,KB5BBB,https://nedecn.org/home/repeaters/b/,,
CT,ELSEWHERE,NORTHFORD,41.37,-72.77,449.475,444.475,-5,1,N1CCC,none,,
CT,BAD,BADTOWN,41.0,-72.0,446.0,451.0,5,1,N1DDD,https://example.com/x/,,
,,,,,,,,,,,,
"""


def test_line_layout_with_long_dashes_and_slips():
    first, second = nedecn.parse_page(LINES_PAGE)
    assert (first["callsign"], first["rx_freq"], first["offset"], first["color_code"]) == ("K1AAA", 449.875, -5.0, 1)
    assert first["talkgroups"] == [[1, 3, "North America"], [1, 759, "SKYWARN"], [2, 3181, "New England"], [2, 8802, "NETAC2"]]
    assert (second["rx_freq"], second["color_code"], second["talkgroups"]) == (145.26, 5, [[2, 9, "Local Site"]])


def test_table_layout():
    (page,) = nedecn.parse_page(TABLE_PAGE)
    assert (page["callsign"], page["rx_freq"], page["offset"], page["color_code"]) == ("KB1BBB", 441.35, 5.0, 7)
    assert page["talkgroups"] == [[1, 3, "North America"], [1, 759, "SKYWARN"], [2, 3150, "Vermont Statewide"]]


def test_sheet_only_links_to_nedecn_org():
    rows = nedecn.parse_sheet(SHEET)
    assert [r["callsign"] for r in rows] == ["K1AAA", "K1AAA", "KB5BBB", "N1CCC", "N1DDD"]
    assert rows[0]["state"] == "Connecticut" and rows[0]["city"] == "Coventry" and rows[0]["lat"] == 41.78
    assert rows[3]["page"] == "" and rows[4]["page"] == ""
    with pytest.raises(nedecn.NedecnError):
        nedecn.parse_sheet("STATE,CALLSIGN\n")


def test_download_takes_details_from_the_pages(monkeypatch):
    fetched = []

    def get(client, url):
        fetched.append(url)
        return {nedecn.SHEET_URL: SHEET, "https://nedecn.org/home/repeaters/a/": LINES_PAGE,
                "https://nedecn.org/home/repeaters/b/": TABLE_PAGE}[url]
    monkeypatch.setattr(nedecn, "_get", get)
    rows = {(r["callsign"], r["rx_freq"]): r for r in nedecn.download(sleep=lambda s: None)}
    assert fetched == [nedecn.SHEET_URL, "https://nedecn.org/home/repeaters/a/", "https://nedecn.org/home/repeaters/b/"]
    assert ("N1DDD", 446.0) not in rows  # transmits outside the ham bands
    assert rows[("KB1BBB", 441.35)]["talkgroups"][-1] == [2, 3150, "Vermont Statewide"]  # the page's callsign wins
    assert rows[("K1AAA", 145.26)]["tx_freq"] == 144.66 and rows[("K1AAA", 145.26)]["color_code"] == 5
    assert rows[("N1CCC", 449.475)]["talkgroups"] == []


def _rep(call, rx, offset, network, cc=1, groups=()):
    return Repeater(callsign=call, city="Town", state="Connecticut", country="United States", rx_freq=rx, offset=offset,
                    color_code=cc, network=network, status="on-air", talkgroups=[Talkgroup(t, s, "") for s, t in groups])


def test_nedecn_list_replaces_radioid_details():
    from web.app import _with_nedecn
    listed = [{"callsign": "K1AAA", "city": "Coventry", "rx_freq": 449.875, "tx_freq": 444.875, "color_code": 1,
               "lat": 41.78, "lon": -72.31, "talkgroups": [[2, 3181, "New England"]]},
              {"callsign": "K1RJZ", "city": "Gilford", "rx_freq": 447.875, "tx_freq": 442.875, "color_code": 9,
               "lat": 43.5, "lon": -71.4, "talkgroups": [[1, 759, "SKYWARN"]]},
              {"callsign": "W1LAS", "city": "Prospect", "rx_freq": 448.175, "tx_freq": 443.175, "color_code": 1,
               "lat": 41.5, "lon": -72.98, "talkgroups": []}]
    saved = [_rep("K1AAA", 449.875, -5.0, "NEDECN", cc=2, groups=[(1, 113)]),
             _rep("KK1RZ", 447.875, -5.0, "nedecn"),           # one of the two lists has a typo
             _rep("KA1OA", 448.0, -5.0, "nedecn"),             # NEDECN does not list it
             _rep("W1ZZZ", 447.875, -5.0, "BrandMeister")]     # same frequency, other network: left alone
    out = {r.callsign: r for r in _with_nedecn("Connecticut", saved, listed)}
    assert out["K1AAA"].color_code == 1 and [(t.timeslot, t.id) for t in out["K1AAA"].talkgroups] == [(2, 3181)]
    assert out["K1AAA"].lat == 41.78 and out["K1AAA"].nedecn == "listed"
    assert out["KK1RZ"].nedecn == "listed" and out["KK1RZ"].color_code == 9
    assert out["KA1OA"].nedecn == "not listed" and out["W1ZZZ"].nedecn == "" and out["W1ZZZ"].color_code == 1
    assert out["W1LAS"].nedecn == "listed" and out["W1LAS"].network == "NEDECN" and out["W1LAS"].tx_freq == 443.175


def test_download_is_once_a_day(tmp_path, monkeypatch):
    from codeplug import repeater_db
    from tests.test_uploads import client
    monkeypatch.setattr(repeater_db.get_connection, "__defaults__", (tmp_path / "repeaters.db",))
    rows = [{"callsign": "K1AAA", "city": "Coventry", "state": "Connecticut", "rx_freq": 449.875, "tx_freq": 444.875,
             "color_code": 1, "lat": 41.78, "lon": -72.31, "talkgroups": [[2, 3181, "New England"]], "page": ""}]
    calls = []
    monkeypatch.setattr(nedecn, "download", lambda **kw: calls.append(1) or rows)
    first = client.put("/api/fetch/nedecn", json={"states": ["Connecticut"]}).json()["messages"]
    again = client.put("/api/fetch/nedecn", json={"states": ["Connecticut"]}).json()["messages"]
    assert calls == [1] and "1 NEDECN repeaters saved, 1 with talkgroups" in first[0]["text"]
    assert "less than a day ago" in again[0]["text"]
    assert any(l["kind"] == "nedecn" for l in client.get("/api/data").json()["lists"])


def test_codeplug_uses_each_networks_own_names():
    from codeplug.builder import CodeplugBuilder
    from codeplug.models import CodeplugRequest
    groups = [Talkgroup(1, 1, "World Wide"), Talkgroup(9998, 1, "Parrot"), Talkgroup(3181, 2, "New England (Mon. 8 PM Net)"),
              Talkgroup(3125, 2, "MA SW"), Talkgroup(759, 1, "SKYWARN")]
    ne = Repeater(callsign="KA1OAN", city="Northampton", state="Massachusetts", country="United States", rx_freq=449.525,
                  offset=-5.0, color_code=1, network="NEDECN", status="on-air", talkgroups=groups)
    bm = Repeater(callsign="W1BBB", city="Otis", state="Massachusetts", country="United States", rx_freq=447.9375,
                  offset=-5.0, color_code=1, network="Brandmister", status="on-air", talkgroups=[Talkgroup(9998, 2, "")])
    plug = CodeplugBuilder(CodeplugRequest(dmr_id=1, callsign="W1ZZZ", city="", state="", name_length=16),
                           bm_talkgroups={3181: "POTA", 1: "Local 1"}).build([ne, bm])
    contacts = {(c.name, c.dmr_id, c.call_type) for c in plug.contacts}
    assert {("NE World", 1, "Group Call"), ("NE Parrot", 9998, "Group Call"), ("NE NewEng", 3181, "Group Call"),
            ("NE MA 3125", 3125, "Group Call"), ("NE SKYWARN", 759, "Group Call")} <= contacts
    assert ("BM Parrot", 9998, "Private Call") in contacts
    assert [z.name for z in plug.zones] == ["KA1OAN NRT449 NE", "W1BBB OTS4479 BM"]
    ne_zone = next(z for z in plug.zones if z.name.endswith("NE"))
    assert not any("Disc" in ch for ch in ne_zone.channels)            # no BrandMeister disconnect on NEDECN
    assert any("Disc" in ch for ch in plug.zones[1].channels)


def test_one_name_per_network_and_number():
    from codeplug.defaults import tg_abbrev
    assert [tg_abbrev(8801, d, True) for d in ("NETAC1", "NETAC 1", "NE TAC1")] == ["NETAC1"] * 3
    assert tg_abbrev(8802, "NE Tac 2", True) == "NETAC2"
    assert [tg_abbrev(1, d, True) for d in ("Northeast", "North America*", "Audio Watch", "Worldwide")] == [
        "NEast", "NAmer", "AudioW", "World"]


def test_unnamed_talkgroups_show_the_whole_number():
    from codeplug.defaults import tg_abbrev
    from codeplug.builder import make_contact_name
    assert tg_abbrev(312525) == "312525"
    assert make_contact_name("BM", 312525, "", 16) == "BM 312525"
    assert make_contact_name("BM", 3143216, "", 16) == "BM 3143216"


def test_hotspot_names_from_catalog_and_no_clash():
    from codeplug.builder import CodeplugBuilder
    from codeplug.models import CodeplugRequest
    req = CodeplugRequest(dmr_id=1, callsign="W1ZZZ", city="", state="", name_length=16,
                          hotspot_talkgroup_ids=[50297, 9071, 9072])
    plug = CodeplugBuilder(req, bm_talkgroups={50297: "JOTA Malaysia", 9071: "JOTA Tac 1", 9072: "JOTA Tac 2"}).build([])
    names = {c.dmr_id: c.name for c in plug.contacts}
    assert (names[50297], names[9071], names[9072]) == ("BM JOTA Malaysia", "BM JOTA Tac 1", "BM JOTA Tac 2")
    assert names[4000] == "BM Disc"


def test_state_and_numbered_names():
    from codeplug.defaults import tg_abbrev
    from codeplug.builder import make_contact_name
    assert make_contact_name("HS", 3133, "New Hampshire", 16) == "HS NH 3133"
    assert make_contact_name("HS", 3154, "West Virginia - 10 Minute Limit", 16) == "HS WV 3154"
    assert make_contact_name("HS", 3151, "Virginia", 16) == "HS VA 3151"
    assert tg_abbrev(282, "Georgia") == "Georgi"                       # the country, not the state
    ct = "Region 3 / QSO 3 (PTT on demand 10 minute inactivity timeout)"
    assert make_contact_name("CA", 8904, ct, 16, own_name=True) == "CA Region3"
    assert make_contact_name("CA", 8901, "CT Statewide 2", 16, own_name=True) == "CA CT 8901"
    assert tg_abbrev(9072, "JOTA Tac 2") == "JOTA2"
    assert [tg_abbrev(2049881, "XRF088 A"), tg_abbrev(2049882, "XRF088 B")] == ["XRF088A", "XRF088B"]
    assert tg_abbrev(3181, "New England (Mon. 8 PM Net)", True) == "NewEng"
    assert tg_abbrev(1, "World Wide (PTT on demand 5 min inactivity timeout)", True) == "World"


def test_hotspot_full_names():
    from codeplug.builder import CodeplugBuilder, make_hotspot_full_name
    from codeplug.models import CodeplugRequest
    assert make_hotspot_full_name(98638, "Amateur Radio", 16) == "BM Amateur Radio"
    assert make_hotspot_full_name(3154, "West Virginia - 10 Minute Limit", 16) == "BM West Virginia"
    assert make_hotspot_full_name(9, "Emergency Communications", 16) == "BM Emergency"      # whole words only
    assert make_hotspot_full_name(3133, "New Hampshire", 12) == "BM NH 3133"     # a state cut in half reads badly
    assert make_hotspot_full_name(3133, "New Hampshire", 16) == "BM New Hampshire"
    assert make_hotspot_full_name(206, "Belgium", 16) == "BM Belgium"
    assert make_hotspot_full_name(312525, "", 16) == "BM 312525"
    req = CodeplugRequest(dmr_id=1, callsign="W1ZZZ", city="", state="", name_length=16,
                          hotspot_talkgroup_ids=[31270, 31276])
    plug = CodeplugBuilder(req, bm_talkgroups={31270: "Minnesota Statewide", 31276: "Minnesota Statewide"}).build([])
    names = {c.dmr_id: c.name for c in plug.contacts}
    assert (names[31270], names[31276]) == ("BM MN Statewide", "BM MN 31276")   # same name: the number is added


def test_clashing_state_names_use_codes():
    from codeplug.builder import CodeplugBuilder
    from codeplug.models import CodeplugRequest
    req = CodeplugRequest(dmr_id=1, callsign="W1ZZZ", city="", state="", name_length=16, hotspot_talkgroup_ids=[31361, 31431])
    plug = CodeplugBuilder(req, bm_talkgroups={31361: "New York TAC", 31431: "New York TAC"}).build([])
    names = {c.dmr_id: c.name for c in plug.contacts}
    assert (names[31361], names[31431]) == ("BM New York TAC", "BM NY TAC 31431")


@pytest.mark.parametrize("tg_id,bm_name,name", [
    (31332, "New Hampshire North", "BM NH North"), (31250, "Massachusetts TAC", "BM MA TAC"),
    (31204, "Central Kansas", "BM Central KS"), (31444, "Rhode Island Digital Link", "BM RI Digital"),
    (31605, "USA - Area 5", "BM USA Area 5"), (31262, "Mi5-STATEWIDE2", "BM Mi5-STATEWIDE"),
    (31620, "Kings of Digital", "BM Kings"), (31375, "The Hornet's Nest", "BM The Hornets"),
    (31090, "Connecticut TAC", "BM CT TAC"), (2261, "Cafe Gratis YO", "BM Cafe Gratis"),
    (31134, "North Georgia", "BM North Georgia"), (282, "Georgia", "BM Georgia"),
    (3102, "Alaska - 10 Minute Limit", "BM Alaska"), (3137, "North Carolina - 10 Minute Limit", "BM NC 3137"),
])
def test_hotspot_full_name_rules(tg_id, bm_name, name):
    from codeplug.builder import make_hotspot_full_name
    assert make_hotspot_full_name(tg_id, bm_name, 16) == name


@pytest.mark.parametrize("tg, name, width, expected", [
    (31285, "NorthEast MS", 14, "BM NE MS"), (31493, "Northeast Utah", 14, "BM NE Utah"),
    (31124, "South-East-Florida", 14, "BM SE Florida"), (31124, "South-East-Florida", 12, "BM SE FL"),
    (31167, "Southeastern Idaho", 14, "BM SE Idaho"), (31225, "Southeast Louisiana", 14, "BM SE LA"),
    (31393, "SouthEast Ohio", 14, "BM SE Ohio"), (2351, "North West England", 14, "BM NW England"),
    (93, "North America", 14, "BM N America"), (93, "North America", 12, "BM N America"),  # not a bare "BM North"
    (7, "South America", 14, "BM S America"), (31342, "North", 14, "BM North"),
])
def test_regions_keep_what_tells_them_apart(tg, name, width, expected):
    from codeplug.builder import make_hotspot_full_name
    assert make_hotspot_full_name(tg, name, width) == expected


def test_names_differing_only_in_capitals_are_kept_apart():
    from codeplug.builder import CodeplugBuilder
    from codeplug.models import CodeplugRequest
    req = CodeplugRequest(dmr_id=1, callsign="W1ZZZ", city="", state="", name_length=14,
                          hotspot_talkgroup_ids=[1111, 2222])
    plug = CodeplugBuilder(req, bm_talkgroups={1111: "Ozark", 2222: "OZARK"}).build([])
    names = [c.name for c in plug.contacts if c.dmr_id in (1111, 2222)]
    assert len({n.casefold() for n in names}) == 2, names


def test_hotspot_talkgroups_carry_their_network_and_share_contacts_with_repeaters():
    from codeplug.builder import CodeplugBuilder
    from codeplug.models import CodeplugRequest, Repeater, Talkgroup
    req = CodeplugRequest(dmr_id=1, callsign="W1ZZZ", city="", state="", name_length=14, include_hotspot=True,
                          hotspot_freq=438.8, hotspot_talkgroup_ids=[3125, 93])
    rep = Repeater("W1AAA", "Town", "Massachusetts", "United States", 444.0, 5.0, 1, "BrandMeister", "on-air",
                   [Talkgroup(3125, 2, "Massachusetts")])
    plug = CodeplugBuilder(req, bm_talkgroups={3125: "Massachusetts", 93: "North America"}).build([rep])
    hotspot = {c.name for c in plug.channels if c.rx_freq == 438.8}
    assert "BM N America" in hotspot and not any(n.startswith("HS") for n in hotspot)  # BM, as on repeaters
    ma = [c for c in plug.contacts if c.dmr_id == 3125]
    assert len(ma) == 1 and ma[0].name in hotspot  # the repeater and the hotspot dial one contact
    assert any(z.name.startswith("W1AAA TWN") for z in plug.zones), [z.name for z in plug.zones]


def test_dmr_channels_are_named_call_sign_town_code_talk_group():
    from codeplug.builder import CodeplugBuilder, dmr_channel_name
    from codeplug.models import CodeplugRequest
    assert dmr_channel_name("n1ww", "GRD", "MA", 14) == "N1WW GRD MA"
    assert dmr_channel_name("N1WW", "GRD", "TAC310", 14) == "N1WW GRDTAC310"      # squeezed to fit
    assert dmr_channel_name("N1WW", "GRD", "TAC310", 16) == "N1WW GRD TAC310"
    assert dmr_channel_name("N1WW", "GRD", "SKYWARN", 14) == "N1WW SKYWARN"      # no room for the town
    req = CodeplugRequest(dmr_id=1, callsign="W1ZZZ", city="", state="", name_length=14)
    reps = [Repeater("N1ATP", "Otis", "Massachusetts", "United States", f, 5.0, 1, "BrandMeister", "on-air",
                     talkgroups=[Talkgroup(91, 1, "Worldwide")]) for f in (447.9375, 448.9375)]
    plug = CodeplugBuilder(req).build(reps)
    names = [c.name for c in plug.channels]
    assert "N1ATP 447 WW" in names and "N1ATP 448 WW" in names   # one call sign, two sites: the frequency tells them apart
