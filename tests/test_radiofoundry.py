"""The RadioFoundry export: a qdmr codeplug file (YAML) for RadioFoundry's Codeplug Editor."""
import io
import zipfile
from unittest.mock import patch

import pytest
import yaml
from fastapi.testclient import TestClient

from codeplug import radiofoundry
from codeplug.models import Channel, Codeplug, Contact, RXGroup, Zone
from tests.test_wavex import REPEATERS, REQUEST, SAVED_REFLECTORS
from web.app import app


class QdmrLoader(yaml.SafeLoader):
    """qdmr's `!default ""` means the radio's own value."""


QdmrLoader.add_constructor("!default", lambda loader, node: "!default")


def load(text: str) -> dict:
    return yaml.load(text, Loader=QdmrLoader)


@pytest.fixture
def client():
    return TestClient(app)


def generate(client, **changes):
    with patch("web.app._repeaters_in", return_value=REPEATERS):
        resp = client.post("/api/generate", json={**REQUEST, "firmware": "radiofoundry", **changes})
    assert resp.status_code == 200, resp.text
    zf = zipfile.ZipFile(io.BytesIO(resp.content))
    return resp, zf, load(zf.read(radiofoundry.YAML_FILE).decode())


def by_id(items, kind=None):
    out = {}
    for item in items:
        if kind is None:
            out[item["id"]] = item
        else:
            (k, body), = item.items()
            out[body["id"]] = (k, body)
    return out


def test_the_file_is_a_qdmr_codeplug(client):
    resp, zf, doc = generate(client)
    assert set(zf.namelist()) == {"README.txt", "codeplug.yaml"}
    assert "_RadioFoundry_" in resp.headers["content-disposition"]
    assert doc["version"] == radiofoundry.QDMR_VERSION and doc["settings"]["defaultID"] == "id1"
    assert doc["radioIDs"] == [{"dmr": {"id": "id1", "name": "KQ9I", "number": 3179879}}]
    contacts = by_id(doc["contacts"], kind=True)
    lists = by_id(doc["groupLists"])
    channels = by_id(doc["channels"], kind=True)
    zones = {z["name"]: z for z in doc["zones"]}
    # every reference names an element the file defines
    for z in doc["zones"]:
        assert z["B"] == [] and all(c in channels for c in z["A"])
    for g in doc["groupLists"]:
        assert all(c in contacts for c in g["contacts"])
    for kind, ch in channels.values():
        assert kind in ("dmr", "fm") and len(ch["name"]) <= radiofoundry.NAME_LEN
        if kind == "dmr":
            assert ch.get("contact") is None or ch["contact"] in contacts
            assert ch.get("groupList") is None or ch["groupList"] in lists
    # the repeater: 442.0625 MHz, sending 5 MHz up, colour code 1
    rpt = [ch for k, ch in channels.values() if k == "dmr" and ch["rxFrequency"] == "442.06250 MHz"]
    assert rpt and all(ch["txFrequency"] == "447.06250 MHz" and ch["colorCode"] == 1 for ch in rpt)
    # the analog repeater with its tone
    fm, = [ch for k, ch in channels.values() if k == "fm"]
    assert (fm["rxFrequency"], fm["txFrequency"], fm["txTone"], fm["rxTone"]) == ("146.76000 MHz", "146.16000 MHz",
                                                                                  {"ctcss": "107.2 Hz"}, None)
    assert any(n.startswith("HS") for n in zones)
    assert doc["radioFoundry"] == {"modeSettings": {"YSF": {"callsign": "KQ9I"}}}
    readme = zf.read("README.txt").decode()
    assert "Codeplug Editor" in readme and "CREDITS" in readme and "radiofoundry.org/docs/spec/qdmr-yaml" in readme


def test_p25_and_nxdn_reflectors_become_hotspot_channels(client):
    with patch("codeplug.repeater_db.dvref_reflectors", return_value=SAVED_REFLECTORS):
        resp, zf, doc = generate(client, hotspot_tx_freq=438.55,
                                 reflectors={"p25": ["10200"], "nxdn": ["65000"], "ysf": ["00006"], "m17": ["002"]})
    channels = by_id(doc["channels"], kind=True)
    contacts = {body["id"]: body for (k, body) in by_id(doc["contacts"], kind=True).values()}
    zones = {z["name"]: [channels[c][1] for c in z["A"]] for z in doc["zones"]}
    assert "HS YSF" not in zones and "HS M17" not in zones    # no room setting; M17 isn't built
    p25, = zones["HS P25"]
    assert p25["radioFoundry"] == {"mode": "P25", "settings": {"squelch": 0, "rxNac": 0xF7E, "txNac": 0x293}}
    assert contacts[p25["contact"]]["number"] == 10200 and contacts[p25["contact"]]["type"] == "GroupCall"
    nxdn, = zones["HS NXDN"]
    assert nxdn["radioFoundry"]["mode"] == "NXDN"
    assert nxdn["radioFoundry"]["settings"] == {"rate9600": False, "squelch": 0, "rxRan": 0, "txRan": 1}
    assert contacts[nxdn["contact"]]["number"] == 65000
    for ch in (p25, nxdn):
        assert (ch["rxFrequency"], ch["txFrequency"], ch["power"]) == ("433.55000 MHz", "438.55000 MHz", "Low")
    readme = zf.read("README.txt").decode()
    assert "HS P25: 1 hotspot channels" in readme and "HS NXDN: 1 hotspot channels" in readme


def test_limits_are_kept_and_said():
    contacts = [Contact(name=f"TG {n}", dmr_id=n, call_type="Group Call") for n in range(1, 1100)]
    channels = [Channel(name=f"Ch {n}", channel_type="Digital", rx_freq=440 + n / 1000, tx_freq=445 + n / 1000,
                        color_code=1, timeslot=1, tx_contact=f"TG {n}", rx_group="") for n in range(1, 1100)]
    zones = [Zone(name=f"Z{z}", channels=[f"Ch {n}" for n in range(z * 10 + 1, z * 10 + 11)]) for z in range(70)]
    groups = [RXGroup(name=f"L{n}", contacts=[f"TG {m}" for m in range(1, 40)]) for n in range(80)]
    text, notes, counts = radiofoundry.build_yaml(Codeplug(contacts, groups, channels, zones), "KB1RXE", 3104600)
    doc = load(text)
    assert len(doc["contacts"]) == radiofoundry.CONTACTS and len(doc["groupLists"]) == radiofoundry.GROUP_LISTS
    assert all(len(g["contacts"]) == radiofoundry.GROUP_LIST_CONTACTS for g in doc["groupLists"])
    assert len(doc["zones"]) == radiofoundry.ZONES and len(doc["channels"]) == radiofoundry.ZONES * 10
    said = " ".join(notes)
    assert "75 talk groups left out" in said and "4 RX group lists left out" in said and "zones left out" in said


def test_tones_and_names():
    assert radiofoundry._tone("127.3") == "{ctcss: 127.3 Hz}"
    assert radiofoundry._tone("D023N") == "{dcs: 23}" and radiofoundry._tone("D754I") == "{dcs: -754}"
    assert radiofoundry._tone("None") == "~" and radiofoundry._tone("") == "~"
    assert radiofoundry._name("Ünïcode name that is long") == "?n?code name tha"
    assert load("x: " + radiofoundry._q('He said "hi": #1'))["x"] == 'He said "hi": #1'


def test_saved_firmware_can_be_radiofoundry(client):
    assert client.put("/api/settings", json={"firmware": "radiofoundry"}).status_code == 200
    assert client.get("/api/settings").json()["firmware"] == "radiofoundry"
    client.put("/api/settings", json={"firmware": "factory"})


def test_the_nxdn_id_goes_in_mode_settings(client):
    resp, zf, doc = generate(client, nxdn_id=12345)
    assert doc["radioFoundry"]["modeSettings"]["NXDN"] == {"unitId": 12345}


def _station(prefix: str, rx: float, tgs: list[int], zone: str | None = None):
    chans = [Channel(name=f"{prefix} {n}", channel_type="Digital", rx_freq=rx, tx_freq=rx + 5, color_code=1,
                     timeslot=1 + i % 2, tx_contact=f"TG {n}", rx_group="None") for i, n in enumerate(tgs)]
    return chans, Zone(name=zone or f"{prefix} DMR", channels=[c.name for c in chans])


def test_each_repeater_gets_a_list_of_its_talk_groups_shared_when_the_same():
    """RadioFoundry plays only a channel's own talk group and its list, so a repeater's channels share one list."""
    contacts = [Contact(name=f"TG {n}", dmr_id=n, call_type="Group Call") for n in range(1, 60)]
    a, za = _station("Alpha", 442.5, [1, 2, 3])
    b, zb = _station("Bravo", 443.5, [3, 2, 1])         # the same talk groups: the same list
    c, zc = _station("Charlie", 444.5, [7])             # one talk group: no list needed
    d, zd = _station("Delta", 445.5, list(range(10, 50)), zone="HS Wide Area")   # 40: cut to 32
    text, notes, counts = radiofoundry.build_yaml(Codeplug(contacts, [], a + b + c + d, [za, zb, zc, zd]), "KB1RXE", 1)
    doc = load(text)
    numbers = {body["id"]: body["number"] for (k, body) in by_id(doc["contacts"], kind=True).values()}
    lists = {g["id"]: g for g in doc["groupLists"]}
    assert [g["name"] for g in doc["groupLists"]] == ["Alpha DMR", "HS Wide Area"]
    channels = [body for item in doc["channels"] for body in item.values()]
    named = {ch["name"]: ch for ch in channels}
    first = lists[named["Alpha 1"]["groupList"]]
    assert [numbers[c] for c in first["contacts"]] == [1, 2, 3]
    assert {named[f"Bravo {n}"]["groupList"] for n in (1, 2, 3)} == {named["Alpha 1"]["groupList"]}
    assert "groupList" not in named["Charlie 7"]
    hs = lists[named["Delta 10"]["groupList"]]
    assert len(hs["contacts"]) == radiofoundry.GROUP_LIST_CONTACTS and numbers[hs["contacts"][0]] == 10
    said = " ".join(notes)
    assert "RX group lists: 2" in said and "1 RX group lists kept only their first 32" in said
    assert counts["lists"] == 2


def test_lists_past_the_radios_76_are_left_out_and_said():
    contacts = [Contact(name=f"TG {n}", dmr_id=n, call_type="Group Call") for n in range(1, 400)]
    chans, zones = [], []
    for r in range(80):                                   # 80 repeaters with their own talk groups, two a zone
        c, _ = _station(f"R{r}", 440 + r / 100, [2 * r + 1, 2 * r + 2])
        chans += c
        if r % 2:
            zones.append(Zone(name=f"Z{r // 2}", channels=[x.name for x in chans[-4:]]))
    text, notes, _ = radiofoundry.build_yaml(Codeplug(contacts, [], chans, zones), "KB1RXE", 1)
    assert len(load(text)["groupLists"]) == radiofoundry.GROUP_LISTS
    assert any(n.startswith("4 RX group lists left out") for n in notes)
    # zones past the radio's 68 make no lists
    many = [Zone(name=f"Y{r}", channels=[f"R{r} {2 * r + 1}", f"R{r} {2 * r + 2}"]) for r in range(80)]
    text, notes, _ = radiofoundry.build_yaml(Codeplug(contacts, [], chans, many), "KB1RXE", 1)
    assert len(load(text)["groupLists"]) == radiofoundry.ZONES and not any("lists left out" in n for n in notes)
