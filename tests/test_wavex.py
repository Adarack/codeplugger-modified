"""The WaveX export: files the WaveX CPS (wavexradio.com/dm32/cps) imports, within WaveX's limits."""

import copy
import csv
import io
import json
import zipfile
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from codeplug import csv_export
from codeplug.models import Channel, Codeplug, Contact, Repeater, Talkgroup, Zone
from web.app import app

REQUEST = {
    "dmr_id": 3179879, "callsign": "KQ9I", "city": "Chicago", "state": "Illinois",
    "locations": [{"city": "Chicago", "state": "Illinois"}], "networks": ["BrandMeister"],
    "selected_repeaters": ["W9XYZ:442.06250:447.06250:1:Illinois:Chicago"],
    "hotspot_tg_ids": [91, 93], "manual_hotspot_tgs": [{"tg_id": 12345, "name": "Custom TG"}],
    "selected_analog": [{"callsign": "W9TET", "name": "W9TET Analog", "city": "Chicago", "state": "Illinois",
                         "rx_freq": 146.760, "tx_freq": 146.160, "ctcss_encode": "107.2"}],
    "hotspot_freq": 433.550, "power": "High", "country": "United States", "initials": "JD", "name_length": 16,
}
REPEATERS = [Repeater(callsign="W9XYZ", city="Chicago", state="Illinois", country="United States",
                      rx_freq=442.0625, offset=5.0, color_code=1, network="BrandMeister", status="on-air",
                      talkgroups=[Talkgroup(3122, 1, "Illinois"), Talkgroup(91, 1, "Worldwide")])]


@pytest.fixture
def client():
    return TestClient(app)


# A project as the WaveX CPS saves it (Backups > Save project) after reading a radio
PROJECT = {
    "format": "wavex-dm32-channel-manager", "version": 1, "firmware": "WaveX DM-32 1.8", "saved": "2026-12-01",
    "zones": [{"name": "Old zone", "members": [0], "x": None}],
    "records": [{"name": "Old chan", "rx": 146520000, "tx": 146520000, "mode": 0, "wide": True, "rxTone": 0,
                 "txTone": 0, "cc": 1, "ts": 1, "tg": 0, "group": True, "power": 0, "sq": 0, "rxg": 0,
                 "skip": False, "x": None}],
    "rxg": [{"name": "Mine", "tgs": [91, 93]}] + [{"name": "", "tgs": []} for _ in range(15)],
    "memories": [{"name": "Weather", "rx": 162550000}], "memKnown": True,
    "identity": {"known": True, "call": "KQ9I", "ssid": 7, "dmrId": 3179879, "nxdnId": 0, "nxdnTg": 0,
                 "nxdnRan": 0, "p25Off": False, "p25Nac": 659, "p25Tg": 1},
    "contacts": [], "talkgroupNames": [{"type": "DMR", "number": 91, "name": "Old name"},
                                       {"type": "DMR", "number": 777, "name": "Kept"}],
    "base": None, "radioFirmware": "1.8",
    "dmrContacts": [{"name": "Parrot", "id": 9990, "call": "Group"}],
    "repeaters": [{"name": "Near rpt", "rx": 443700000, "tx": 448700000, "tone": 719, "lat": 42.28, "lon": -72.4,
                   "wide": True, "mode": "FM", "cc": 1, "ts": 1, "tg": 0, "rxTone": 719}],
    "satellites": [{"name": "ISS", "num": 25544, "down": 145800000, "up": 145800000, "tone": 0}],
    "position": None, "settings": {"version": "1.8", "rows": {"SET_TZ": 6}, "extra": {"fmp1": 993}},
    "bootPicture": None,
}


def project(**changes):
    return {**copy.deepcopy(PROJECT), **changes}


def generate(client, **changes):
    with patch("web.app._repeaters_in", return_value=REPEATERS):
        resp = client.post("/api/generate", json={**REQUEST, **changes})
    assert resp.status_code == 200, resp.text
    return resp, zipfile.ZipFile(io.BytesIO(resp.content))


def rows(zf, name):
    return list(csv.DictReader(io.StringIO(zf.read(name).decode("utf-8"))))


def test_factory_is_still_the_default(client):
    resp, zf = generate(client, wavex_project=project())  # a project is ignored for the factory CPS
    assert {"channels.csv", "zones.csv", "talk_groups.csv", "dmr_id.csv"} <= set(zf.namelist())
    assert not any(n.startswith("wavex_") for n in zf.namelist())
    assert "_WaveX" not in resp.headers["content-disposition"]


def wavex(client, **changes):
    return generate(client, firmware="wavex", wavex_project=project(), **changes)


def test_wavex_needs_a_project_read_from_a_radio(client):
    with patch("web.app._repeaters_in", return_value=REPEATERS):
        post = lambda p: client.post("/api/generate", json={**REQUEST, "firmware": "wavex", "wavex_project": p})
        assert "Save project" in post(None).json()["detail"]
        assert "not a WaveX project" in post({"format": "something else"}).json()["detail"]
        assert "newer" in post(project(version=2)).json()["detail"]
        unread = project(identity={"known": False, "call": "", "dmrId": 0})
        resp = post(unread)
        assert resp.status_code == 400 and "call sign and DMR ID" in resp.json()["detail"]


def test_wavex_project(client):
    resp, zf = wavex(client, wavex_keep_zones=False)
    assert sorted(zf.namelist()) == ["README.txt", "wavex_project.json"]
    assert "_WaveX_" in resp.headers["content-disposition"]
    out = json.loads(zf.read("wavex_project.json"))
    # what the user saved is kept
    for key in ("format", "version", "identity", "rxg", "memories", "memKnown", "repeaters", "satellites",
                "settings", "dmrContacts", "radioFirmware", "firmware"):
        assert out[key] == PROJECT[key], key
    # the codeplug's zones and channels replace the project's
    recs = out["records"]
    assert "Old chan" not in {r["name"] for r in recs} and "Old zone" not in {z["name"] for z in out["zones"]}
    assert all(len(r["name"]) <= 14 for r in recs) and all(len(z["name"]) <= 16 for z in out["zones"])
    assert all(0 <= i < len(recs) for z in out["zones"] for i in z["members"])
    assert sorted({i for z in out["zones"] for i in z["members"]}) == list(range(len(recs)))
    dmr = [r for r in recs if r["mode"] == 1]
    rep = next(r for r in dmr if r["rx"] == 442062500)
    assert (rep["tx"], rep["cc"], rep["wide"], rep["rxTone"], rep["txTone"]) == (447062500, 1, False, 0, 0)
    assert {r["tg"] for r in dmr if r["rx"] == 442062500} >= {3122, 91}
    fm = next(r for r in recs if r["mode"] == 0)
    assert (fm["rx"], fm["tx"], fm["txTone"], fm["rxTone"], fm["wide"], fm["power"]) == \
        (146760000, 146160000, 1072, 0, True, 3)
    hs = [r for r in dmr if r["rx"] == 433550000]
    assert hs and all(r["tx"] == r["rx"] and r["power"] == 1 for r in hs)
    # talk group names: the codeplug's, then the project's own for other numbers
    names = {t["number"]: t["name"] for t in out["talkgroupNames"]}
    assert {91, 3122, 12345, 777} <= set(names) and names[777] == "Kept" and names[91] != "Old name"
    assert all(t["type"] == "DMR" and len(t["name"]) <= 12 for t in out["talkgroupNames"])
    readme = zf.read("README.txt").decode()
    assert "wavexradio.com/dm32/cps" in readme and "Backups > Open file" in readme and "Generated " in readme
    assert "KQ9I, 3179879" in readme


def test_wavex_names_are_cut_to_14_even_when_16_is_saved(client):
    _, zf = wavex(client, name_length=16)
    assert max(len(r["name"]) for r in json.loads(zf.read("wavex_project.json"))["records"]) <= 14


def test_firmware_is_remembered(client):
    assert client.put("/api/settings", json={"firmware": "wavex"}).json()["firmware"] == "wavex"
    assert client.get("/api/settings").json()["firmware"] == "wavex"
    assert client.put("/api/settings", json={"firmware": "chirp"}).status_code == 422


def test_tones_names_and_network_prefixes():
    assert [csv_export._wavex_tone(t) for t in ("None", "", "100.0", "107.2", "67.0", "D023N", "D023I", "D754N")] == \
        [0, 0, 1000, 1072, 670, 0x8013, 0xC013, 0x81EC]
    assert csv_export._wavex_ascii("Café “Ö” – 1", 20) == 'Cafe "O" - 1'
    assert [csv_export._without_network(n) for n in ("BM World", "NE NewEng", "HS Parrot", "Custom TG", "World")] == \
        ["World", "NewEng", "Parrot", "Custom TG", "World"]


def test_one_name_for_each_number_and_the_limit():
    contacts = [Contact("BM World", 91, "Group Call"), Contact("NE World", 91, "Group Call"),
                Contact("HS Parrot", 9990, "Private Call"), Contact("BM 312525", 312525, "Group Call")]
    contacts += [Contact(f"BM TG{i}", 100000 + i, "Group Call") for i in range(600)]
    plug = Codeplug(contacts=contacts, rx_groups=[], channels=[], zones=[])
    out, notes = csv_export.build_wavex_project(plug, project())
    names = out["talkgroupNames"]
    assert len(names) == csv_export.WAVEX_TG_NAMES
    assert names[0] == {"type": "DMR", "number": 91, "name": "World"}
    assert not {9990, 312525} & {n["number"] for n in names}  # private calls, and names that are only numbers
    assert any("511" in p for p in csv_export.wavex_problems(plug)) and any("left out" in n for n in notes)


def test_limits_and_channels_outside_zones():
    chans = [Channel(f"C{i}", "Analog", 146.52, 146.52, 0, 1, "", "") for i in range(4100)]
    zones = [Zone(f"Z{i}", [f"C{j}" for j in range(i * 30, i * 30 + 30)]) for i in range(130)]
    plug = Codeplug(contacts=[], rx_groups=[], channels=chans, zones=zones)
    out, _ = csv_export.build_wavex_project(plug, project())
    assert len(out["zones"]) == csv_export.WAVEX_ZONES and len(out["records"]) <= csv_export.WAVEX_CHANNELS
    assert sum(len(z["members"]) for z in out["zones"]) <= csv_export.WAVEX_MEMBERS
    assert len(csv_export.wavex_problems(plug)) == 3
    loose = Codeplug(contacts=[], rx_groups=[], channels=chans[:2], zones=[Zone("Z", ["C0"])])
    out, _ = csv_export.build_wavex_project(loose, project())
    assert [z["name"] for z in out["zones"]] == ["Z", "Other"] and len(out["records"]) == 2


def test_dmr_contacts_are_added_only_when_asked(client):
    _, zf = wavex(client, wavex_add_dmr_contacts=True)
    out = json.loads(zf.read("wavex_project.json"))
    ids = [c["id"] for c in out["dmrContacts"]]
    assert ids[0] == 9990 and {3122, 91} <= set(ids) and len(ids) == len(set(ids))
    assert "talk groups added to the radio's DMR contacts" in zf.read("README.txt").decode()
    unread = project()
    del unread["dmrContacts"]
    plug = Codeplug(contacts=[Contact("BM World", 91, "Group Call")], rx_groups=[], channels=[], zones=[])
    out, notes = csv_export.build_wavex_project(plug, unread, add_dmr_contacts=True)
    assert "dmrContacts" not in out and "No DMR contacts were added" in notes[0]
    full = project(dmrContacts=[{"name": f"T{i}", "id": 500000 + i, "call": "Group"} for i in range(255)])
    out, notes = csv_export.build_wavex_project(plug, full, add_dmr_contacts=True)
    assert len(out["dmrContacts"]) == 255 and "1 left out" in notes[0]


def test_another_radios_project(client):
    _, zf = generate(client, firmware="wavex", dmr_id=3100001,
                     wavex_project=project(identity={**PROJECT["identity"], "call": "N0CALL"}))
    out = json.loads(zf.read("wavex_project.json"))
    assert out["identity"]["call"] == "N0CALL"  # the radio's own, as saved
    assert "made for DMR ID 3100001, but the project's radio has 3179879" in zf.read("README.txt").decode()


def test_address_book_becomes_a_radioid_list():
    plug = Codeplug(contacts=[], rx_groups=[], channels=[Channel("A", "Analog", 146.52, 146.52, 0, 1, "", "")],
                    zones=[Zone("Z", ["A"])],
                    address_book=[{"radio_id": 3104600, "callsign": "kb1rxe", "name": "Pat Q Public",
                                   "city": "Belchertown", "state": "Massachusetts", "country": "United States"}])
    zf = zipfile.ZipFile(io.BytesIO(csv_export.write_wavex_zip(plug, project())))
    assert sorted(zf.namelist()) == ["README.txt", "wavex_dmr_ids.csv", "wavex_project.json"]
    row = next(csv.DictReader(io.StringIO(zf.read("wavex_dmr_ids.csv").decode())))
    assert row == {"Radio ID": "3104600", "Callsign": "KB1RXE", "First Name": "Pat", "Last Name": "Q Public",
                   "City": "Belchertown", "State": "Massachusetts", "Country": "United States"}
    assert "Import wavex_dmr_ids.csv" in zf.read("README.txt").decode()


def test_readmes_credit_this_project_the_original_and_every_source(client):
    plug = Codeplug(contacts=[], rx_groups=[], channels=[], zones=[])
    readmes = [zipfile.ZipFile(io.BytesIO(csv_export.write_wavex_zip(plug, project()))).read("README.txt").decode(),
               zipfile.ZipFile(io.BytesIO(csv_export.write_zip(plug))).read("README.txt").decode(),
               wavex(client)[1].read("README.txt").decode(), generate(client)[1].read("README.txt").decode()]
    for readme in readmes:  # every source, used or not
        assert readme.count("\nCREDITS\n") == 1
        credits = readme.split("\nCREDITS\n", 1)[1]
        for link in ("https://github.com/Adarack/codeplugger-modified", "https://github.com/jimdawdy-hub/codeplugger",
                     "https://radioid.net/", "https://www.repeaterbook.com/", "https://nedecn.org/",
                     "https://brandmeister.network/", "https://www.census.gov/"):
            assert link in credits, link


def test_every_download_the_app_offers_has_a_credit():
    """A new data source must be credited: add it to csv_export.DATA_CREDITS."""
    from web.app import _DOWNLOADS
    for service in _DOWNLOADS:
        assert service.split("_")[0] in csv_export.DATA_CREDITS, service
    assert "census" in csv_export.DATA_CREDITS  # town locations, codeplug/places.py


SAVED_REFLECTORS = {
    "ysf": [{"designator": "00006", "name": "HELLAS Zone A"}, {"designator": "12345", "name": "Not ticked"}],
    "p25": [{"designator": 10200, "name": "North America"}],
    "nxdn": [{"designator": 65000, "name": "World Wide"}],
    "m17": [{"designator": "002", "name": "CumbriaCQ.com M17", "modules": ["A"]}],
}


def test_ticked_reflectors_become_hotspot_channels_in_their_modes(client):
    with patch("codeplug.repeater_db.dvref_reflectors", return_value=SAVED_REFLECTORS):
        resp, zf = generate(client, firmware="wavex", wavex_project=project(),
                            reflectors={"ysf": ["00006"], "p25": ["10200"], "nxdn": ["65000"], "m17": ["002"]})
    out = json.loads(zf.read("wavex_project.json"))
    zones = {z["name"]: [out["records"][i] for i in z["members"]] for z in out["zones"]}
    assert [r["mode"] for r in zones["HS NXDN"]] == [2] and zones["HS NXDN"][0]["tg"] == 65000
    assert zones["HS P25"][0]["mode"] == 3 and zones["HS P25"][0]["tg"] == 10200
    ysf, = zones["HS YSF"]                       # the ticked one only
    assert ysf["mode"] == 6 and ysf["x"] == {"f26": 0, "f28": 0x80, "s35": [6, 0, 0, 0, 0]} and ysf["name"] == "HELLAS Zone A"
    m17, = zones["HS M17"]
    assert m17["mode"] == 7 and m17["name"].startswith("M17-002 A") and m17["x"]["s35"][3] == ord("A")
    for r in ysf, m17, *zones["HS P25"], *zones["HS NXDN"]:
        assert r["rx"] == r["tx"] == 433_550_000 and r["power"] == csv_export.WAVEX_POWER["Low"]
    names = {(t["type"], t["number"]): t["name"] for t in out["talkgroupNames"]}
    assert names[("P25", 10200)] == "North Americ" and names[("NXDN", 65000)] == "World Wide"
    assert names[("YSF", 6)] == "HELLAS Zone" and names[("DMR", 777)] == "Kept"
    assert "HS YSF: 1 hotspot channels" in zf.read("README.txt").decode()


def test_reflectors_are_left_out_of_the_factory_files(client):
    with patch("codeplug.repeater_db.dvref_reflectors", return_value=SAVED_REFLECTORS):
        resp, zf = generate(client, reflectors={"p25": ["10200"]})
    assert "HS P25" not in zf.read("zones.csv").decode()


def test_m17_names_follow_wavex_alphabet():
    assert csv_export._b40("M17-USA") and csv_export._b40("URF001")
    assert csv_export._b40("M17-TOOLONG") == 0 and csv_export._b40("M17_X") == 0
    assert csv_export.wavex_mode_record("p25", {"designator": 70000, "name": "too big"}, 433_550_000) is None


def test_a_duplex_hotspot_is_programmed_like_a_repeater(client):
    """WPSD's duplex hotspot sends on 439.755 and listens on 434.755: the radio listens on the first, sends on the
    second, in every hotspot channel (catalog, manual, disconnect and the WaveX reflector channels)."""
    resp, zf = generate(client, hotspot_freq=439.755, hotspot_tx_freq=434.755)
    zones = {r["Zone Name"]: r for r in rows(zf, "zones.csv")}
    hs = [z for z in zones if z.startswith("HS")]
    assert hs
    names = {n for z in hs for n in zones[z]["Channel Members"].split("|") if n}
    chans = [r for r in rows(zf, "channels.csv") if r["Channel Name"] in names]
    assert chans and any(r["Channel Name"] == "Custom TG" for r in chans)
    for r in chans:
        assert (r["RX Frequency[MHz]"], r["TX Frequency[MHz]"]) == ("439.75500", "434.75500"), r["Channel Name"]

    with patch("codeplug.repeater_db.dvref_reflectors", return_value=SAVED_REFLECTORS):
        resp, zf = generate(client, firmware="wavex", wavex_project=project(), reflectors={"ysf": ["00006"]},
                            hotspot_freq=439.755, hotspot_tx_freq=434.755)
    out = json.loads(zf.read("wavex_project.json"))
    ysf, = [out["records"][i] for z in out["zones"] if z["name"] == "HS YSF" for i in z["members"]]
    assert (ysf["rx"], ysf["tx"]) == (439_755_000, 434_755_000)
    assert "439.7550 MHz (transmitting on 434.7550)" in zf.read("README.txt").decode()


def test_a_blank_hotspot_input_stays_simplex(client):
    resp, zf = generate(client, hotspot_tx_freq=0)
    chans = {r["Channel Name"]: r for r in rows(zf, "channels.csv")}
    assert chans["Custom TG"]["RX Frequency[MHz]"] == chans["Custom TG"]["TX Frequency[MHz]"] == "433.55000"
    assert client.post("/api/generate", json={**REQUEST, "hotspot_tx_freq": -1}).status_code == 422


def test_readme_counts_every_zone_and_channel_written(client):
    """The hotspot channels of other modes are in the project, so the README's totals count them too."""
    with patch("codeplug.repeater_db.dvref_reflectors", return_value=SAVED_REFLECTORS):
        resp, zf = generate(client, firmware="wavex", wavex_project=project(), reflectors={"p25": ["10200"], "ysf": ["00006"]})
    out = json.loads(zf.read("wavex_project.json"))
    dmr = sum(r["mode"] == 1 for r in out["records"]); fm = sum(r["mode"] == 0 for r in out["records"])
    head = f'{len(out["zones"])} zones, {len(out["records"])} channels ({dmr} DMR, {fm} FM, 1 P25, 1 YSF).'
    assert head in zf.read("README.txt").decode()


def test_the_nxdn_id_fills_a_project_without_one(client):
    resp, zf = generate(client, firmware="wavex", wavex_project=project(), nxdn_id=12345)
    assert json.loads(zf.read("wavex_project.json"))["identity"]["nxdnId"] == 12345
    ident = {**PROJECT["identity"], "nxdnId": 777}
    resp, zf = generate(client, firmware="wavex", wavex_project=project(identity=ident), nxdn_id=12345)
    assert json.loads(zf.read("wavex_project.json"))["identity"]["nxdnId"] == 777    # the radio's stays
    assert "NXDN ID 777 is kept" in zf.read("README.txt").decode()


def test_zones_you_made_in_the_wavex_cps_are_kept_and_checked(client):
    from codeplug import history, repeater_db, users
    fm = {**PROJECT["records"][0]}
    dmr = {**fm, "name": "N1WW Gardner", "mode": 1, "rx": 145340000, "tx": 144740000, "cc": 3, "tg": 0}
    home = project(zones=[{"name": "Old zone", "members": [0], "x": None},
                          {"name": "Home", "members": [1, 2, 3, 3], "x": None}],
                   records=[fm, {**fm, "name": "2m Calling", "rx": 146550000, "tx": 146550000}, dmr, {**fm, "name": "Old chan"}])
    conn = repeater_db.get_connection()   # "Old zone" was one of this app's codeplugs: replaced, not kept
    history.record(conn, users.user_id() or 1, "wavex", {"zones": 1, "zone_names": ["Old zone"]})
    conn.close()
    resp, zf = generate(client, firmware="wavex", wavex_project=home)
    out = json.loads(zf.read("wavex_project.json"))
    names = [z["name"] for z in out["zones"]]
    assert names[-1] == "Home" and "Old zone" not in names
    kept = [out["records"][m] for m in out["zones"][-1]["members"]]
    assert [r["name"] for r in kept] == ["2m Calling", "N1WW Gardner", "Old chan", "Old chan"]
    assert kept[2] is not None and out["zones"][-1]["members"][2] == out["zones"][-1]["members"][3]   # one record
    problems = " ".join(json.loads(resp.headers["X-Codeplug-Problems"]))
    assert "Home, channel 2 (N1WW Gardner): DMR without a talk group" in problems
    assert "Home, channel 4 (Old chan): the same as channel 3" in problems
    assert "Kept from your WaveX project: Home" in zf.read("README.txt").decode()
    resp, zf = generate(client, firmware="wavex", wavex_project=home, wavex_keep_zones=False)
    made = json.loads(zf.read("wavex_project.json"))["records"][0]   # a channel this codeplug makes
    home = project(zones=[{"name": "Home", "members": [0, 1, 2], "x": None}],
                   records=[{**made, "name": "Old name"}, {**made, "name": "Other old"}, {**fm, "name": "Mine"}])
    resp, zf = generate(client, firmware="wavex", wavex_project=home)
    out = json.loads(zf.read("wavex_project.json"))
    kept = [out["records"][m] for m in out["zones"][-1]["members"]]
    assert [r["name"] for r in kept] == [made["name"], "Mine"]   # the codeplug's own channel, once, with its name
    assert out["zones"][-1]["members"][0] < len(out["records"]) - 1 and "another zone" not in resp.headers.get("X-Codeplug-Problems", "")
    assert "2 of their channels are set like this codeplug's own" in zf.read("README.txt").decode()
    resp, zf = generate(client, firmware="wavex", wavex_project=home, wavex_keep_zones=False)
    assert "Home" not in [z["name"] for z in json.loads(zf.read("wavex_project.json"))["zones"]]


def test_names_use_every_character_the_firmware_keeps(client):
    resp, zf = generate(client, name_length=8)    # the old setting is ignored: the factory CPS keeps 16
    names = [r["Channel Name"] for r in rows(zf, "channels.csv")]
    assert max(map(len, names)) > 8 and all(len(n) <= 16 for n in names)
    resp, zf = wavex(client, name_length=8)       # WaveX keeps 14
    out = json.loads(zf.read("wavex_project.json"))
    assert 8 < max(len(r["name"]) for r in out["records"]) <= 14


def test_nxdn_and_p25_reflector_names_start_with_the_mode():
    refl = {"designator": "97", "name": "URF097"}
    assert csv_export.wavex_mode_record("nxdn", refl, 439755000)["name"] == "NX 97 URF097"
    assert csv_export.wavex_mode_record("p25", refl, 439755000)["name"] == "P25 97 URF097"
    from codeplug import radiofoundry
    names = [n for _, rows, _, _ in radiofoundry._mode_channels({"p25": [refl], "nxdn": [refl]}, 439.755, 0) for n, _ in rows]
    assert names == ["P25 97 URF097", "NX 97 URF097"]
