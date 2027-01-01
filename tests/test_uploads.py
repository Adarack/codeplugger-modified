"""Uploading repeater lists. All repeaters here are made up."""
import csv
import io
import zipfile
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from codeplug import repeater_db, user_lists
from codeplug.builder import CodeplugBuilder
from codeplug.models import CodeplugRequest, Repeater, Talkgroup
from web.app import app

client = TestClient(app)
RB = (b'"Sequence Number",band,Country,State,Region,Location,"Output Frequency","Input Frequency","Call Sign",'
      b'"Repeater Notes","CTCSS Tones",Sponsor\r\n'
      b'1,x,US,VERMONT,,"Town, North Hill",146.940000,146.340000,W1AAA,o100.0,100.0,\r\n'
      b'2,x,US,VERMONT,,Hill,443.200000,448.200000,W1BBB,oD073e,073,\r\n'
      b'3,x,US,"NEW HAMPSHIRE",,Lake,145.230000,144.630000,W1CCC,o,,\r\n'
      b'4,x,US,VERMONT,,Out,224.100000,222.500000,W1DDD,o100.0,100.0,\r\n')
RID = (b'Type,Locator / ID,Callsign,City,State / Province,Country,Frequency,Offset,Access,Trustee / Source,Details,'
       b'Latitude,Longitude,Status\r\n'
       b'DMR,1,W1EEE,Far,Vermont,United States,441.00000,+5.000,2,,"Time Slot #1 Group Call 3 = North America (PTT)<br>'
       b'Time Slot #2 - Group Call 8902 = Region 1 / QSO 1<br>Time Slot #2 - Group Call 8903 = Region 2 / QSO 2*",0,0,on-air\r\n'
       b'DMR,2,W1FFF,<b>Bare</b>,Vermont,United States,442.00000,+5.000,1,,,0,0,on-air\r\n'
       b'DMR,3,W1GGG,NoColor,Vermont,United States,443.00000,+5.000,,,,0,0,on-air\r\n'
       b'DMR,4,W1HHH,NoFreq,Vermont,United States,,+5.000,1,,,0,0,on-air\r\n')
VERMONT = {"locations": [{"city": "", "state": "Vermont"}]}


@pytest.fixture(autouse=True)
def database(tmp_path, monkeypatch):
    monkeypatch.setattr(repeater_db.get_connection, "__defaults__", (tmp_path / "repeaters.db",))


def put(raw):
    return client.put("/api/data", content=raw)


def analog():
    return {r["callsign"]: r for r in client.post("/api/search-analog", json=VERMONT).json()["repeaters"]}


def lists():
    return {d["kind"]: d for d in client.get("/api/data").json()["lists"]}


def test_repeaterbook_upload():
    r = put(RB).json()
    assert (r["kind"], r["saved"], r["unusable"]) == ("repeaterbook", 3, 1)
    found = analog()
    assert set(found) == {"W1AAA", "W1BBB"}
    assert (found["W1AAA"]["name"], found["W1AAA"]["tx_freq"], found["W1AAA"]["ctcss_encode"]) == ("W1AAA TWN14694", 146.34, "100.0")   # 16, the factory CPS's own
    assert found["W1BBB"]["ctcss_encode"] == "D073N"
    assert lists()["repeaterbook"]["states"] == ["New Hampshire", "Vermont"]


def test_second_upload_updates_and_keeps_the_rest():
    put(RB)
    put(b"\r\n".join(RB.split(b"\r\n")[:2]).replace(b"146.340000", b"147.540000").replace(b"100.0,100.0", b"88.5,88.5"))
    found = analog()
    assert set(found) == {"W1AAA", "W1BBB"}
    assert (found["W1AAA"]["tx_freq"], found["W1AAA"]["ctcss_encode"]) == (147.54, "88.5")
    assert lists()["repeaterbook"]["count"] == 3


def test_radioid_upload_search_and_generate():
    assert (put(RID).json()["saved"], lists()["radioid"]["count"]) == (2, 2)
    with patch("codeplug.radioid._file", side_effect=AssertionError("went online")):
        found = client.post("/api/search-repeaters", json={**VERMONT, "use_uploaded": True}).json()["repeaters"]
        assert {r["callsign"]: (r["tx_freq"], r["color_code"], r["talkgroup_count"], r["selected"]) for r in found} == {
            "W1EEE": (446.0, 2, 3, True), "W1FFF": (447.0, 1, 0, False)}
        resp = client.post("/api/generate", json={
            **VERMONT, "use_uploaded": True, "dmr_id": 1234567, "callsign": "W1ZZZ", "city": "", "state": "Vermont",
            "networks": [], "selected_repeaters": [r["key"] for r in found if r["selected"]], "hotspot_tg_ids": [], "initials": "ZZ"})
    assert resp.status_code == 200, resp.text
    z = zipfile.ZipFile(io.BytesIO(resp.content))
    rows = lambda n: list(csv.DictReader(io.StringIO(z.read(n).decode())))
    ids = {r["Name"]: r["ID"] for r in rows("talk_groups.csv")}
    sent = [(ids[c["TX Contact"]], c["Time Slot"], c["Color Code"]) for c in rows("channels.csv")]
    assert sent[:3] == [("3", "Slot 1", "2"), ("8902", "Slot 2", "2"), ("8903", "Slot 2", "2")]


def test_sites_sharing_a_callsign_and_frequency_are_kept_apart():
    head, row = RID.split(b"\r\n")[:2]
    bare = row.split(b',"Time')[0] + b",,0,0,on-air"          # same site, listed again without talkgroups
    other = row.replace(b"Far,", b"Near,").replace(b"+5.000,2,", b"+5.000,7,")
    r = put(b"\r\n".join([head, row, other, bare])).json()
    assert (r["saved"], r["repeated"]) == (2, 1)
    found = client.post("/api/search-repeaters", json={**VERMONT, "use_uploaded": True}).json()["repeaters"]
    assert {(f["city"], f["color_code"], f["talkgroup_count"]) for f in found} == {("Far", 2, 3), ("Near", 7, 3)}
    resp = client.post("/api/generate", json={
        **VERMONT, "use_uploaded": True, "dmr_id": 1234567, "callsign": "W1ZZZ", "city": "", "state": "Vermont",
        "networks": [], "hotspot_tg_ids": [], "initials": "ZZ",
        "selected_repeaters": [f["key"] for f in found if f["city"] == "Near"]})
    channels = zipfile.ZipFile(io.BytesIO(resp.content)).read("channels.csv").decode()
    assert {c["Color Code"] for c in csv.DictReader(io.StringIO(channels))} == {"7"}


def test_search_names_states_with_nothing_saved():
    put(RID)
    both = {"locations": [{"city": "", "state": "Vermont"}, {"city": "", "state": "Maine"}]}
    assert client.post("/api/search-repeaters", json=both).json()["missing_states"] == ["Maine"]


def test_delete_removes_only_that_list():
    put(RB), put(RID)
    conn = repeater_db.get_connection()
    repeater_db.insert_repeater(conn, source="pdf:x", callsign="W1PDF", state="Vermont", rx_freq=147.0, tx_freq=147.6)
    conn.commit()
    conn.close()
    assert client.delete("/api/data/repeaterbook").json()["removed"] == 3
    assert set(analog()) == {"W1PDF"} and set(lists()) == {"radioid"}
    assert client.delete("/api/data/nope").status_code == 404


@pytest.mark.parametrize("raw,text", [
    (b"a,b\n1,2\n", "not a RepeaterBook"), (b"", "not a RepeaterBook"), (b"\x00\xff\xfe", "not a RepeaterBook"),
    (b"Location,Name,Frequency,Duplex,Offset,Tone,rToneFreq\n", "CHIRP"),
    (RB.split(b"\r\n")[0] + b"\r\n", "No usable"),
])
def test_unusable_files(raw, text):
    r = put(raw)
    assert r.status_code == 400 and text in r.json()["detail"]
    assert lists() == {}


def test_too_large(monkeypatch):
    monkeypatch.setattr(user_lists, "MAX_BYTES", 50)
    assert put(RB).status_code == 413


def test_other_sites_cannot_upload():
    r = client.options("/api/data", headers={"Origin": "https://example.org", "Access-Control-Request-Method": "PUT"})
    assert "access-control-allow-origin" not in r.headers
    assert client.post("/api/data", content=RB).status_code == 405  # a form could send POST


def test_talkgroups_with_the_same_short_name_keep_their_own_ids():
    rep = Repeater("W1AAA", "Town", "Vermont", "United States", 441.0, 5.0, 1, "BrandMeister", "on-air",
                   [Talkgroup(8902, 2, "Region 1"), Talkgroup(8903, 2, "Region 2"), Talkgroup(8904, 2, "Region 3")])
    plug = CodeplugBuilder(CodeplugRequest(dmr_id=1, callsign="W1ZZZ", city="", state="Vermont",
                                           include_hotspot=False)).build([rep])
    ids = {c.name: c.dmr_id for c in plug.contacts}
    assert len(ids) == len(plug.contacts)
    assert [ids[c.tx_contact] for c in plug.channels][:3] == [8902, 8903, 8904]
    assert all(len(n) <= 12 for n in ids)


def test_repeaterbook_export_with_modes():
    put(b'Output Freq,Input Freq,Offset,Uplink Tone,Downlink Tone,Call,"Location",County,State,Modes,Digital Access\r\n'
        b'146.940000,146.34000,-,100.0,88.5,W1AAA,"Town - North Hill",X,Vermont,FM EchoLink ,\r\n'
        b'443.200000,448.20000,+,D073,,W1BBB,"Hill",X,Vermont,FM DMR ,1\r\n'
        b'145.230000,144.63000,-,CSQ,CSQ,W1CCC,"Lake",X,Vermont,FM ,\r\n'
        b'145.250000,144.65000,-,,,W1DMR,"Lake",X,Vermont,DMR ,1\r\n'
        b'145.270000,144.67000,-,,,,"No call",X,Vermont,FM ,\r\n')
    assert {c: (r["tx_freq"], r["ctcss_encode"], r["from_repeaterbook"]) for c, r in analog().items()} == {
        "W1AAA": (146.34, "100.0", True), "W1BBB": (448.2, "D073N", True), "W1CCC": (144.63, "None", True)}
    assert lists()["repeaterbook"]["count"] == 3


def test_travel_plus_export_is_accepted_with_a_warning():
    r = put(RB).json()
    assert r["saved"] == 3 and "Travel Plus" in r["warning"] and "(1 in this file)" in r["warning"]
    assert '"CSV" under "Maps and data"' in r["warning"]
    assert put(RID).json()["warning"] == ""


def test_best_export_has_no_warning_and_chirp_points_to_it():
    plain = (b'Output Freq,Input Freq,Offset,Uplink Tone,Downlink Tone,Call,"Location",County,State,Modes,Digital Access\r\n'
             b'146.940000,146.34000,-,100.0,,W1AAA,"Town",X,Vermont,FM ,\r\n')
    assert put(plain).json()["warning"] == ""
    assert "Maps and data" in put(b"Location,Name,Frequency,Duplex,Offset,Tone,rToneFreq\n").json()["detail"]


def test_settings_are_saved_on_the_server():
    assert client.get("/api/settings").json() == {"dmr_id": None, "nxdn_id": None, "states": [], "origin": "", "max_miles": 0, "hide_unknown": True, "name_length": 12, "firmware": "factory", "keep_copy": True, "wpsd_url": "", "selections": {}}
    assert client.put("/api/settings", json={"dmr_id": 3100001}).status_code == 200
    r = client.put("/api/settings", json={"states": ["Vermont", "Maine", "Vermont"]}).json()
    assert (r["dmr_id"], r["states"]) == (3100001, ["Vermont", "Maine"])
    for bad in ({"states": ["Nowhere"]}, {"dmr_id": 0}, {"dmr_id": 2 ** 24}, {"states": "Vermont"}):
        assert client.put("/api/settings", json=bad).status_code == 422
    assert client.put("/api/settings", json={"states": []}).json()["states"] == []


def test_repeaters_in_both_lists_are_labelled_and_export_can_pick_one_mode():
    import io
    import zipfile
    put(RID)
    put(RB.replace(b"146.940000,146.340000,W1AAA", b"441.000000,446.000000,W1EEE"))  # W1EEE is also in the DMR list
    where = {"locations": [{"city": "", "state": "Vermont"}]}
    dmr = client.post("/api/search-repeaters", json=where).json()["repeaters"]
    analog = client.post("/api/search-analog", json=where).json()["repeaters"]
    both = {r["callsign"] for r in dmr if r["also_fm"]}
    assert both == {"W1EEE"} == {r["callsign"] for r in analog if r["also_dmr"]}
    assert not all(r["also_dmr"] for r in analog)
    body = {**where, "dmr_id": 3100001, "callsign": "W1ZZZ", "city": "", "state": "Vermont", "networks": [],
            "selected_repeaters": [r["key"] for r in dmr], "hotspot_tg_ids": [91], "initials": "ZZ",
            "selected_analog": [{k: r[k] for k in ("callsign", "name", "rx_freq", "tx_freq", "ctcss_encode", "state")}
                                for r in analog]}
    def kinds(mode):
        r = client.post("/api/generate", json={**body, "export": mode})
        if r.status_code != 200:
            return r.status_code
        z = zipfile.ZipFile(io.BytesIO(r.content))
        rows = z.read("channels.csv").decode().splitlines()[1:]
        return {line.split(",")[2] for line in rows}, "talk_groups.csv" in z.namelist()
    assert kinds("both") == ({"Digital", "Analog"}, True)
    assert kinds("digital") == ({"Digital"}, True)
    assert kinds("analog") == ({"Analog"}, False)
    assert client.post("/api/generate", json={**body, "export": "analog", "selected_analog": []}).status_code == 400
    assert client.post("/api/generate", json={**body, "export": "neither"}).status_code == 422


def test_analog_names_use_the_start_of_the_frequency():
    from web.app import _analog_names
    raw = [{"city": c, "rx": f} for c, f in (("Bridgeport", 441.7), ("Bridgeport", 146.61), ("Bridgeport", 441.3),
                                              ("Bridgeport", 441.325), ("Bridgeport", 146.61), ("Mendon", 146.61))]
    assert _analog_names(raw) == ["Bridgep441.7", "Bridgepor146", "Bridgep441.3", "Bridge441.32", "Bridgepo146b", "Mendon"]


def test_talk_group_file_is_alphabetical():
    from codeplug import csv_export
    from codeplug.models import Codeplug, Contact
    contacts = [Contact(n, i, "Group Call") for n, i in (("Worldwide", 91), ("Local", 9), ("North America", 93), ("local", 8))]
    plug = Codeplug(contacts=contacts, rx_groups=[], channels=[], zones=[])
    rows = [line.split(",") for line in csv_export.write_talk_groups_csv(plug).splitlines()[1:]]
    assert [(r[0], r[1]) for r in rows] == [("1", "local"), ("2", "Local"), ("3", "North America"), ("4", "Worldwide")]


def test_dmr_outside_ham_bands_is_dropped():
    from codeplug import user_lists
    assert user_lists.in_ham_bands(146.94, 146.34) and user_lists.in_ham_bands(443.35, 448.35)
    assert not user_lists.in_ham_bands(446.0, 451.0) and not user_lists.in_ham_bands(162.55, 162.55)
    row = dict(color=1, call="W1ZZZ", city="Town", state="MA", country="United States", network="BM", groups={})
    assert user_lists._dmr(446.0, 5.0, **row) is None
    assert user_lists._dmr(446.0, -5.0, **row)["tx_freq"] == 441.0


def test_dmr_names_use_the_start_of_the_frequency():
    from codeplug.builder import freq_label, make_channel_name, make_zone_name, MAX_NAME_LEN
    assert freq_label(443.36, [443.36, 442.875]) == "443"
    assert freq_label(443.35, [443.35, 443.9]) == "443.3"
    assert freq_label(146.94, [146.94, 146.94]) == "146"
    assert make_zone_name("Gunstock Mtn", "443", "BrandMeister") == "Gunsto443 BM"
    assert make_zone_name("Gunstock Mtn", "", "BrandMeister") == "GunstockM BM"
    assert make_channel_name("Gunstock Mtn", "442", 91, 1, "Worldwide") == "Gunsto442 WW"
    for freq in ("443.35", "443.375"):
        assert len(make_channel_name("Bow", freq, 310, 1, "TAC 310")) <= MAX_NAME_LEN


def test_name_length_is_chosen_by_the_user():
    from codeplug.builder import CodeplugBuilder
    from codeplug.models import CodeplugRequest, Repeater, Talkgroup
    from web.app import _analog_names
    reps = [Repeater(callsign="W1ZZZ", city="Gunstock Mountain", state="New Hampshire", country="United States",
                     rx_freq=f, offset=5.0, color_code=1, network="BrandMeister", status="on-air",
                     talkgroups=[Talkgroup(id=91, timeslot=1, description="Worldwide")]) for f in (442.875, 443.35)]
    for width in (8, 12, 16):
        req = CodeplugRequest(dmr_id=1, callsign="W1ZZZ", city="", state="", name_length=width)
        plug = CodeplugBuilder(req).build(list(reps))
        names = [c.name for c in plug.channels] + [c.name for c in plug.contacts]
        assert all(len(z.name) <= 16 for z in plug.zones)   # zones always use the radio's 16
        assert max(map(len, names)) <= width and len(set(c.name for c in plug.channels)) == len(plug.channels)
    assert plug.zones[0].name == "W1ZZZ GMN4428 BM" and plug.channels[0].name.startswith("W1ZZZ 442")   # two sites: the frequency
    assert _analog_names([{"city": "Bridgeport", "rx": 441.7}, {"city": "Bridgeport", "rx": 146.4}], 16)[0] == "Bridgeport441"
    assert client.put("/api/settings", json={"name_length": 16}).json()["name_length"] == 16
    assert client.put("/api/settings", json={"name_length": 17}).status_code == 422


def test_codeplug_names_analog_channels_at_the_chosen_length():
    from web.app import GenerateRequest, AnalogRepeaterInput
    import inspect, web.app as a
    src = inspect.getsource(a.generate)
    assert "_analog_names(" in src and "req.name_length" in src
    assert AnalogRepeaterInput(name="x", callsign="W1ZZZ", rx_freq=146.94, tx_freq=146.34, ctcss_encode="None", town="Bridgeport").town


def test_zone_names_fit_the_name_length():
    from web.app import _zone_title
    assert _zone_title(["CT 70cm Analog", "CT 70cm FM"], "", 16) == "CT 70cm Analog"
    assert _zone_title(["CT 70cm Analog", "CT 70cm FM"], "2", 12) == "CT 70cm FM2"
    assert _zone_title(["HS Regional TGs", "HS Regional"], "", 12) == "HS Regional"
    assert _zone_title(["HS Regional TGs", "HS Regional"], "", 8) == "HS Regio"


def test_towns_match_whatever_their_capitals():
    from codeplug.builder import CodeplugBuilder
    from codeplug.models import CodeplugRequest, Repeater, Talkgroup
    from web.app import _analog_names
    reps = [Repeater(callsign="N1ATP", city=town, state="Massachusetts", country="United States", rx_freq=f, offset=-5.0,
                     color_code=1, network="BrandMeister", status="on-air", talkgroups=[Talkgroup(id=91, timeslot=1)])
            for town, f in (("OTIS", 447.9375), ("Otis", 448.9375), ("Otis", 449.9375))]
    zones = [z.name for z in CodeplugBuilder(CodeplugRequest(dmr_id=1, callsign="W1ZZZ", city="", state="")).build(reps).zones]
    assert zones == ["N1ATP OTS4479 BM", "N1ATP OTS4489 BM", "N1ATP OTS4499 BM"]   # zones are 16 wide
    assert _analog_names([{"city": "OTIS", "rx": 146.4}, {"city": "Otis", "rx": 447.1}]) == ["Otis146", "Otis447"]


def test_listings_sharing_a_channel_are_flagged(monkeypatch):
    import web.app as a
    from codeplug.models import Repeater
    rep = lambda call, town, net, cc=1: Repeater(callsign=call, city=town, state="Massachusetts", country="United States",
                                                 rx_freq=448.0, offset=-5.0, color_code=cc, network=net, status="")
    monkeypatch.setattr(a, "_repeaters_in", lambda state: [rep("KA1SUN", "Savoy", "BrandMeister"), rep("KA1OA", "savoy", "NEDECN"),
                                                           rep("W1ZZZ", "Savoy", "DMR-MARC", cc=2), rep("W1YYY", "Otis", "BrandMeister")])
    found = {r["callsign"]: r["same_channel"] for r in
             client.post("/api/search-repeaters", json={"locations": [{"city": "", "state": "Massachusetts"}]}).json()["repeaters"]}
    assert found == {"KA1SUN": ["KA1OA"], "KA1OA": ["KA1SUN"], "W1ZZZ": [], "W1YYY": []}


def test_codeplug_readme_is_dated():
    import io, zipfile
    from codeplug import csv_export
    from codeplug.models import Codeplug
    plug = Codeplug(contacts=[], rx_groups=[], channels=[], zones=[])
    readme = zipfile.ZipFile(io.BytesIO(csv_export.write_zip(plug, generated="2026-12-20 19:36"))).read("README.txt").decode()
    assert readme.splitlines()[1] == "Generated 2026-12-20 19:36"


def test_lists_have_a_row_per_state_and_mark_old_ones():
    put(RB)
    conn = repeater_db.get_connection()
    with conn:
        conn.execute("UPDATE repeaters SET imported_at = '2020-01-01 00:00:00' WHERE state = 'Vermont'")
    conn.close()
    r = client.get("/api/data").json()
    rb = lists()["repeaterbook"]
    assert r["stale_days"] == 30 and rb["count"] == 3
    assert [(s["state"], s["count"], s["stale"]) for s in rb["per_state"]] == [("New Hampshire", 1, False), ("Vermont", 2, True)]
    assert client.delete("/api/data/repeaterbook", params={"state": "Vermont"}).json()["removed"] == 2
    assert [s["state"] for s in lists()["repeaterbook"]["per_state"]] == ["New Hampshire"]
    assert set(analog()) == set()                                         # Vermont's are gone, the rest kept


# --- Several accounts ---

@pytest.fixture
def as_user(monkeypatch):
    """Answer the next requests as another account. Returns a function: as_user(name, admin=False) -> id."""
    from codeplug import users
    conn = repeater_db.get_connection()
    users.owner_id(conn)  # the owner exists first, as on a real install
    conn.close()

    def switch(name, admin=False):
        conn = repeater_db.get_connection()
        with conn:
            row = conn.execute("SELECT id FROM users WHERE username = ?", (name,)).fetchone()
            uid = row[0] if row else conn.execute("INSERT INTO users (username, is_admin) VALUES (?, ?)",
                                                  (name, int(admin))).lastrowid
        conn.close()
        monkeypatch.setattr(users, "for_request", lambda scope: uid)
        return uid
    return switch


def rows_of(kind):
    return [(s["state"], s["count"], s["by"], s["mine"], s["can_delete"]) for s in lists()[kind]["per_state"]]


def test_anyone_deletes_their_own_upload_and_only_admins_the_rest(as_user):
    alice = as_user("alice")
    put(RB)
    bob = as_user("bob")
    # RepeaterBook's data is each account's own (its approval: no redistribution): bob neither sees nor uses alice's
    assert "repeaterbook" not in lists()
    r = client.delete("/api/data/repeaterbook", params={"state": "Vermont", "by": str(alice)})
    assert r.status_code == 403 and "Only an admin" in r.json()["detail"]
    assert client.delete("/api/data/repeaterbook").json()["removed"] == 0      # bob has none of his own
    assert set(analog()) == set()
    put(RB)                                                                     # his own copy of the same list
    assert set(analog()) == {"W1AAA", "W1BBB"}

    as_user("alice")
    assert rows_of("repeaterbook") == [("New Hampshire", 1, "alice", True, True), ("Vermont", 2, "alice", True, True)]
    assert client.delete("/api/data/repeaterbook", params={"state": "Vermont", "by": str(alice)}).json()["removed"] == 2
    put(RB)
    as_user("owner")                                                             # an admin: doesn't see them either,
    assert "repeaterbook" not in lists()                                         # but may still delete them
    assert client.delete("/api/data/repeaterbook", params={"state": "Vermont", "by": str(alice)}).json()["removed"] == 2
    as_user("bob")
    assert set(analog()) == {"W1AAA", "W1BBB"}


def test_only_admins_delete_what_a_site_sent(as_user):
    conn = repeater_db.get_connection()
    repeater_db.replace_state(conn, "radioid", "Vermont", user_lists.parse(RID)[1])
    repeater_db.replace_nedecn(conn, [])
    conn.close()
    as_user("alice")
    assert rows_of("radioid") == [("Vermont", 2, "", False, False)]
    for kind, params in (("radioid", {"state": "Vermont", "by": "site"}), ("radioid", {"by": "1"}),
                         ("repeaterbook_api", {"by": "1"}), ("nedecn", {"by": "1"})):
        assert client.delete(f"/api/data/{kind}", params=params).status_code == 403
    # RepeaterBook's downloads belong to whoever downloaded them: "site" means her own
    for params in ({}, {"by": "site"}):
        assert client.delete("/api/data/repeaterbook_api", params=params).json()["removed"] == 0
    assert client.delete("/api/data/radioid", params={"state": "Vermont"}).json()["removed"] == 0   # only her own
    assert lists()["radioid"]["count"] == 2
    as_user("owner")
    assert client.delete("/api/data/radioid", params={"state": "Vermont", "by": "site"}).json()["removed"] == 2


def test_an_upload_never_changes_shared_rows(as_user):
    conn = repeater_db.get_connection()
    repeater_db.replace_state(conn, "radioid", "Vermont", user_lists.parse(RID)[1])   # a site's download
    conn.close()
    as_user("alice")
    r = put(RID).json()
    assert (r["saved"], r["repeated"]) == (0, 2)                  # already shared, so nothing of alice's is added
    assert rows_of("radioid") == [("Vermont", 2, "", False, False)]
    changed = RID.replace(b"442.00000", b"442.50000")
    assert put(changed).json()["saved"] == 1                     # a new repeater is hers
    assert [(s[0], s[1], s[2]) for s in rows_of("radioid")] == [("Vermont", 2, ""), ("Vermont", 1, "alice")]
    conn = repeater_db.get_connection()                          # a new download replaces only the site's rows
    assert repeater_db.replace_state(conn, "radioid", "Vermont", user_lists.parse(RID)[1][:1]) == 1
    conn.close()
    assert [(s[1], s[2]) for s in rows_of("radioid")] == [(1, ""), (1, "alice")]


def test_old_repeaterbook_uploads_become_the_owners():
    from codeplug import users
    conn = repeater_db.get_connection()
    with conn:
        conn.execute("INSERT INTO repeaters (source, callsign, state, rx_freq, tx_freq) "
                     "VALUES ('upload:repeaterbook', 'W1OLD', 'Vermont', 146.0, 146.6)")
    owner = users.owner_id(conn)
    assert conn.execute("SELECT added_by FROM repeaters WHERE callsign = 'W1OLD'").fetchone()[0] == owner
    conn.close()



def test_one_repeater_listed_under_two_towns_is_ticked_once():
    put(RB)
    conn = repeater_db.get_connection()
    rows = []
    for call, city, lat, lon, tone in (
            ("W1XOJ", "East Hartland", 41.997, -72.909, "162.2"),
            ("W1OBQ", "Hartland", 42.005, -72.976, "162.2"),     # 3.5 miles away: the same repeater listed twice
            ("W1FAR", "Faraway", 43.6, -72.97, "162.2"),         # same settings, 110 miles away: another repeater
            ("W1NOL", "Nowhere", None, None, "162.2"),           # no location: never unticked
            ("W1TON", "Hartford", 41.99, -72.95, "100.0")):      # another tone: another channel
        rows.append(user_lists._analog(448.0, 443.0, call, city, "Vermont", "US", tone, lat, lon))
    repeater_db.replace_state(conn, "repeaterbook_api", "Vermont", rows)  # as a RepeaterBook download, with locations
    conn.close()
    found = analog()
    assert found["W1OBQ"]["selected"] and not found["W1XOJ"]["selected"]  # Hartland stays, East Hartland is unticked
    assert found["W1XOJ"]["same_channel"] == ["W1OBQ HRT448"]   # the call sign is in the name
    assert found["W1OBQ"]["same_channel"] == [found['W1XOJ']['name']]
    assert all(r["selected"] and not r["same_channel"] for c, r in found.items() if c not in ("W1OBQ", "W1XOJ"))
