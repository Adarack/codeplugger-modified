"""Repeaters each user adds by hand, of any mode: private, listed with the others, and in the codeplug."""
import io
import json
import sys
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from codeplug import repeater_db, users
from web.app import app

sys.path.insert(0, str(Path(__file__).parent))
from test_wavex import project  # noqa: E402

client = TestClient(app)
MA = {"locations": [{"city": "", "state": "Massachusetts"}]}


@pytest.fixture
def accounts(monkeypatch):
    conn = repeater_db.get_connection()
    owner = users.owner_id(conn)
    with conn:
        conn.execute("INSERT OR IGNORE INTO users (username) VALUES ('alice')")
        alice = conn.execute("SELECT id FROM users WHERE username = 'alice'").fetchone()[0]
        conn.execute("DELETE FROM custom_repeaters")
    conn.close()

    def be(uid):
        monkeypatch.setattr(users, "for_request", lambda scope: uid)
    be(owner)
    return be, owner, alice


def add(**fields):
    body = {"state": "Massachusetts", "city": "Boxford", **fields}
    return client.post("/api/custom-repeaters", json=body)


ALL = [
    dict(mode="FM", name="Hill FM", callsign="W1FM", rx_freq=146.94, tx_freq=146.34, tx_tone="100.0", rx_tone="D023N"),
    dict(mode="DMR", name="Hill DMR", callsign="W1DMR", rx_freq=442.1, tx_freq=447.1, color_code=3, network="Local",
         talkgroups=[{"slot": 1, "id": 91, "name": "World"}, {"slot": 2, "id": 3125, "name": "Mass"}]),
    dict(mode="P25", name="Hill P25", callsign="W1P", rx_freq=443.0, tx_freq=448.0, nac="293", tg=10100),
    dict(mode="NXDN", name="Hill NXDN", callsign="W1N", rx_freq=443.1, tx_freq=448.1, ran=5, tg=65000),
    dict(mode="YSF", name="Hill YSF", callsign="W1Y", rx_freq=147.0, tx_freq=147.6, dgid_up=20, dgid_down=0),
    dict(mode="DSTAR", name="Hill DSTAR", callsign="W1DS", rx_freq=145.15, tx_freq=144.55, module="c"),
    dict(mode="M17", name="Hill M17", callsign="W1M", rx_freq=443.5, tx_freq=448.5, can=4),
    dict(mode="GMRS", name="Hill GMRS", rx_freq=462.6, tx_freq=467.6, tx_tone="141.3", rx_tone="141.3"),
]


def test_adding_checking_changing_and_deleting(accounts):
    be, owner, alice = accounts
    saved = [add(**r).json() for r in ALL]
    assert [r["mode"] for r in saved] == [r["mode"] for r in ALL]
    by_mode = {r["mode"]: r for r in saved}
    assert by_mode["FM"]["settings"] == {"rx_tone": "D023N", "tx_tone": "100.0"}
    assert by_mode["DMR"]["settings"]["talkgroups"][1] == {"id": 3125, "slot": 2, "name": "Mass"}
    assert by_mode["DSTAR"]["settings"] == {"module": "C"}
    assert by_mode["YSF"]["settings"] == {"dgid_up": "20", "dgid_down": "0"}
    # what isn't accepted
    for bad in (dict(mode="FM", name="x", rx_freq=162.4, tx_freq=162.4),            # not a ham band
                dict(mode="DMR", name="x", rx_freq=442.1, tx_freq=447.1),             # no callsign
                dict(mode="GMRS", name="x", rx_freq=462.61, tx_freq=467.61),          # not a GMRS output
                dict(mode="FM", name="x", rx_freq=146.94, tx_freq=146.34, tx_tone="100"),
                dict(mode="FM", name="x", rx_freq=146.94, tx_freq=146.34, state="Nowhere")):
        assert add(**bad).status_code == 422, bad
    fm = by_mode["FM"]["id"]
    r = client.put(f"/api/custom-repeaters/{fm}", json={**ALL[0], "state": "Massachusetts", "name": "Hill Two"})
    assert r.json()["name"] == "Hill Two"
    be(alice)                                                            # not hers: neither seen nor changed
    assert client.get("/api/custom-repeaters").json()["repeaters"] == []
    assert client.put(f"/api/custom-repeaters/{fm}", json={**ALL[0], "state": "Massachusetts"}).status_code == 404
    assert client.delete(f"/api/custom-repeaters/{fm}").status_code == 404
    be(owner)
    assert client.delete(f"/api/custom-repeaters/{fm}").json() == {"removed": 1}
    assert len(client.get("/api/custom-repeaters").json()["repeaters"]) == 7


def test_they_join_every_list_and_replace_a_listed_one(accounts):
    be, owner, alice = accounts
    conn = repeater_db.get_connection()   # a listed FM repeater with the same callsign and output as yours
    repeater_db.insert_repeater(conn, source="pdf:x", callsign="W1FM", city="Elsewhere", state="Massachusetts",
                                rx_freq=146.94, tx_freq=146.34, ctcss_encode="88.5")
    conn.commit()
    conn.close()
    for r in ALL:
        add(**r)
    analog = client.post("/api/search-analog", json=MA).json()["repeaters"]
    assert [(a["name"], a["custom"], a["ctcss_encode"], a["rx_tone"], a["selected"]) for a in analog] == \
        [("Hill FM", True, "100.0", "D023N", True)]                     # the listed one gave way to yours
    dmr = client.post("/api/search-repeaters", json={**MA, "networks": ["BrandMeister"]}).json()["repeaters"]
    assert [(d["callsign"], d["color_code"], d["listed_by"], d["tg_source"], d["talkgroup_count"]) for d in dmr] == \
        [("W1DMR", 3, "Yours", "Yours", 2)]                             # shown whatever networks are chosen
    other = client.post("/api/search-digital", json=MA).json()["repeaters"]
    assert {o["mode"]: (o["name"], o["listed_by"]) for o in other} == {
        m: (f"Hill {m}", ["Yours"]) for m in ("P25", "NXDN", "YSF", "DSTAR", "M17")}
    gmrs = client.post("/api/search-gmrs", json=MA).json()["repeaters"]
    assert [(g["name"], g["access"], g["tx_tone"]) for g in gmrs] == [("Hill GMRS", "Yours", "141.3")]
    assert client.post("/api/search-analog", json={"locations": [{"city": "", "state": "Maine"}]}).json()["repeaters"] == []
    be(alice)
    assert client.post("/api/search-analog", json=MA).json()["repeaters"][0]["name"] != "Hill FM"


def test_the_codeplug_has_them_all(accounts):
    for r in ALL:
        add(**r)
    dmr = client.post("/api/search-repeaters", json={**MA, "networks": []}).json()["repeaters"]
    analog = client.post("/api/search-analog", json=MA).json()["repeaters"]
    other = client.post("/api/search-digital", json=MA).json()["repeaters"]
    gmrs = client.post("/api/search-gmrs", json=MA).json()["repeaters"]
    body = {
        "dmr_id": 3179879, "callsign": "KQ9I", "city": "", "state": "Massachusetts", **MA, "networks": [],
        "selected_repeaters": [d["key"] for d in dmr], "hotspot_tg_ids": [],
        "selected_analog": [{"name": a["name"], "callsign": a["callsign"], "rx_freq": a["rx_freq"], "tx_freq": a["tx_freq"],
                             "ctcss_encode": a["ctcss_encode"], "ctcss_decode": a["rx_tone"], "state": a["state"]}
                            for a in analog],
        "selected_digital": [{k: o[k] for k in ("mode", "callsign", "city", "state", "rx_freq", "tx_freq", "settings", "name")}
                             for o in other],
        "selected_gmrs": [{k: g[k] for k in ("name", "state", "rx_freq", "tx_freq", "rx_tone", "tx_tone")} for g in gmrs],
        "gmrs_listen_only": True, "firmware": "wavex", "wavex_project": project()}
    r = client.post("/api/generate", json=body)
    assert r.status_code == 200, r.text
    proj = json.loads(zipfile.ZipFile(io.BytesIO(r.content)).read("wavex_project.json"))
    text = json.dumps(proj)
    for name in ("Hill FM", "Hill P25", "Hill NXDN", "Hill YSF", "Hill DSTAR", "Hill M17", "Hill GMRS", "Mass"):
        assert name in text, name
    zones = [z.get("name") for z in proj.get("zones", [])]
    assert "GMRS" in zones and any("P25" in (z or "") for z in zones)

    body.update(firmware="factory", wavex_project=None)
    z = zipfile.ZipFile(io.BytesIO(client.post("/api/generate", json=body).content))
    channels = z.read(next(n for n in z.namelist() if n.endswith("channels.csv"))).decode()
    fm = next(line for line in channels.splitlines() if "Hill FM" in line)
    assert "D023N" in fm and "100.0" in fm                              # both your tones
    assert "3125" in " ".join(z.read(n).decode(errors="replace") for n in z.namelist())   # your DMR talkgroup


def test_deleting_an_account_deletes_its_repeaters(accounts):
    be, owner, alice = accounts
    be(alice)
    add(**ALL[0])
    conn = repeater_db.get_connection()
    users.delete(conn, alice, owner)
    assert conn.execute("SELECT COUNT(*) FROM custom_repeaters").fetchone()[0] == 0
    conn.close()
