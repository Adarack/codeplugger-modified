"""The WaveX export: files the WaveX CPS (wavexradio.com/dm32/cps) imports, within WaveX's limits."""

import csv
import io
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


def generate(client, **changes):
    with patch("web.app._repeaters_in", return_value=REPEATERS):
        resp = client.post("/api/generate", json={**REQUEST, **changes})
    assert resp.status_code == 200, resp.text
    return resp, zipfile.ZipFile(io.BytesIO(resp.content))


def rows(zf, name):
    return list(csv.DictReader(io.StringIO(zf.read(name).decode("utf-8"))))


def test_factory_is_still_the_default(client):
    resp, zf = generate(client)
    assert {"channels.csv", "zones.csv", "talk_groups.csv", "dmr_id.csv"} <= set(zf.namelist())
    assert not any(n.startswith("wavex_") for n in zf.namelist())
    assert "_WaveX" not in resp.headers["content-disposition"]


def test_wavex_files(client):
    resp, zf = generate(client, firmware="wavex")
    assert sorted(zf.namelist()) == ["README.txt", "wavex_channels.csv", "wavex_talk_groups.csv"]
    assert "_WaveX_" in resp.headers["content-disposition"]
    text = zf.read("wavex_channels.csv").decode()
    assert text.startswith("Zone,Name,RX MHz,TX MHz,Mode,Wide,RX tone,TX tone,TG / ID,Call,CC,TS,RX list,SQ,Power,Scan skip\r\n")
    chans = rows(zf, "wavex_channels.csv")
    assert chans and all(len(c["Name"]) <= 14 and len(c["Zone"]) <= 16 for c in chans)
    assert all(c["Zone"] for c in chans)
    dmr = [c for c in chans if c["Mode"] == "DMR"]
    assert dmr and all(c["TG / ID"].isdigit() and c["Call"] in ("Group", "Private") and c["CC"] and c["TS"] in ("1", "2") for c in dmr)
    rep = next(c for c in dmr if c["RX MHz"] == "442.0625")
    assert rep["TX MHz"] == "447.0625" and rep["CC"] == "1"
    fm = next(c for c in chans if c["Mode"] == "FM")
    assert (fm["RX MHz"], fm["TX MHz"], fm["TX tone"], fm["RX tone"], fm["Wide"]) == ("146.7600", "146.1600", "107.2", "", "W")
    hs = [c for c in dmr if c["RX MHz"] == "433.5500"]
    assert hs and all(c["TX MHz"] == "" for c in hs)  # simplex: TX left empty, as WaveX writes it
    names = rows(zf, "wavex_talk_groups.csv")
    assert list(names[0]) == ["Type", "Decimal", "Alpha Tag"]
    assert all(n["Type"] == "DMR" and len(n["Alpha Tag"]) <= 12 for n in names)
    ids = [n["Decimal"] for n in names]
    assert len(ids) == len(set(ids)) and {"91", "3122", "12345"} <= set(ids)
    readme = zf.read("README.txt").decode()
    assert "wavexradio.com/dm32/cps" in readme and "3179879" in readme and "Generated " in readme


def test_wavex_names_are_cut_to_14_even_when_16_is_saved(client):
    _, zf = generate(client, firmware="wavex", name_length=16)
    assert max(len(c["Name"]) for c in rows(zf, "wavex_channels.csv")) <= 14


def test_firmware_is_remembered(client):
    assert client.put("/api/settings", json={"firmware": "wavex"}).json()["firmware"] == "wavex"
    assert client.get("/api/settings").json()["firmware"] == "wavex"
    assert client.put("/api/settings", json={"firmware": "chirp"}).status_code == 422


def test_frequencies_tones_and_network_prefixes():
    assert csv_export._wavex_freq(146.52) == "146.5200"
    assert csv_export._wavex_freq(449.9375) == "449.9375"
    assert csv_export._wavex_freq(145.18125) == "145.18125"
    assert [csv_export._wavex_tone(t) for t in ("None", "", "100.0", "D023N")] == ["", "", "100.0", "D023N"]
    assert [csv_export._without_network(n) for n in ("BM World", "NE NewEng", "HS Parrot", "Custom TG", "World")] == \
        ["World", "NewEng", "Parrot", "Custom TG", "World"]


def test_one_name_for_each_number_and_the_limit():
    contacts = [Contact("BM World", 91, "Group Call"), Contact("NE World", 91, "Group Call"),
                Contact("HS Parrot", 9990, "Private Call"), Contact("BM 312525", 312525, "Group Call")]
    contacts += [Contact(f"BM TG{i}", 100000 + i, "Group Call") for i in range(600)]
    plug = Codeplug(contacts=contacts, rx_groups=[], channels=[], zones=[])
    names = list(csv.DictReader(io.StringIO(csv_export.write_wavex_tg_names_csv(plug))))
    assert len(names) == csv_export.WAVEX_TG_NAMES
    assert names[0] == {"Type": "DMR", "Decimal": "91", "Alpha Tag": "World"}
    assert not {"9990", "312525"} & {n["Decimal"] for n in names}  # private calls, and names that are only numbers
    assert any("511" in p for p in csv_export.wavex_problems(plug))


def test_address_book_becomes_a_radioid_list():
    plug = Codeplug(contacts=[], rx_groups=[], channels=[Channel("A", "Analog", 146.52, 146.52, 0, 1, "", "")],
                    zones=[Zone("Z", ["A"])],
                    address_book=[{"radio_id": 3104600, "callsign": "kb1rxe", "name": "Pat Q Public",
                                   "city": "Belchertown", "state": "Massachusetts", "country": "United States"}])
    files = csv_export.build_wavex_file_map(plug)
    assert sorted(files) == ["wavex_channels.csv", "wavex_dmr_ids.csv"]
    row = next(csv.DictReader(io.StringIO(files["wavex_dmr_ids.csv"])))
    assert row == {"Radio ID": "3104600", "Callsign": "KB1RXE", "First Name": "Pat", "Last Name": "Q Public",
                   "City": "Belchertown", "State": "Massachusetts", "Country": "United States"}
