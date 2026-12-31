"""GMRS repeaters from each user's own myGMRS.com KML exports: listed nearest first, exported only after the warning."""
import io
import zipfile

import pytest
from fastapi.testclient import TestClient

from codeplug import mygmrs, repeater_db, users
from web.app import app

client = TestClient(app)


def mark(name, freq="462.600 MHz", out="110.9 Hz", inp="110.9 Hz", kind="Open System", rid=101, at="-70.70,42.01,0",
         notes="<p>Pl tone 110.9</p>"):
    return f"""<Placemark><name>{name}</name><description><![CDATA[<table>
      <tr><th align="left">Status:</th><td>Online</td></tr>
      <tr><th align="left">Updated:</th><td>03/08/2026</td></tr>
      <tr><th align="left">Type:</th><td>{kind}</td></tr>
      <tr><th align="left">Owner:</th><td><a href="https://mygmrs.com/user/X">X</a></td></tr>
      <tr><th align="left">Frequency:</th><td>{freq}</td></tr>
      <tr><th align="left">Output Tone:</th><td>{out}</td></tr>
      <tr><th align="left">Input Tone:</th><td>{inp}</td></tr></table>
      <p><strong><a href="https://mygmrs.com/repeater/{rid}">View on myGMRS.com</a></strong></p>{notes}
      <p><img src="data:image/png;base64,AAAA"></p>]]></description>
      <Point><coordinates>{at}</coordinates></Point></Placemark>"""


def kml(*marks):
    return ('<?xml version="1.0" encoding="UTF-8"?><kml xmlns="http://www.opengis.net/kml/2.2"><Document>'
            + "".join(marks) + "</Document></kml>").encode()


MA = kml(mark("Near Hill"), mark("Far Town", "462.675 MHz", "Unlisted", "413 DPL", "Members Only (Paid)", 102,
                                 "-73.10,42.50,0", ""),
         mark("Not GMRS", "446.000 MHz", rid=103))
NH = kml(mark("Lake Top", "462.550 MHz", "No Tone", "100.0 Hz", rid=201, at="-71.20,42.90,0"))


def test_a_big_export_with_pictures_is_accepted(two_accounts):
    """New York's export is 15 MB, 14 MB of it pictures in owners' notes: they are dropped, and the file is read."""
    picture = "A" * (13 * 1024 * 1024)
    big = kml(mark("Pictured", notes=f'<p>Our site</p><p><img src="data:image/jpeg;base64,{picture}"></p>'))
    assert len(big) > 12 * 1024 * 1024
    r = put_kml(big, "NY")
    assert r.status_code == 200 and r.json()["saved"] == 1
    assert search(states=("New York",))["repeaters"][0]["notes"] == "Our site"
    assert client.put("/api/data", content=b"a,b\n" + b"x" * (13 * 1024 * 1024)).status_code == 413   # CSVs: 12 MB


def test_reading_an_export():
    rows, unusable = mygmrs.parse_kml(MA)
    assert unusable == 1                                        # 446 MHz is not a GMRS repeater output
    near, far = rows
    assert (near["name"], near["rx_freq"], near["tx_freq"], near["rx_tone"], near["tx_tone"]) == \
        ("Near Hill", 462.6, 467.6, "110.9", "110.9")
    assert (far["rx_tone"], far["tx_tone"], far["rx_tone_text"], far["access"]) == \
        ("None", "D413N", "Unlisted", "Members Only (Paid)")
    assert (near["lat"], near["lon"], near["mygmrs_id"], near["status"], near["updated"]) == \
        (42.01, -70.70, 101, "Online", "03/08/2026")
    assert near["notes"] == "Pl tone 110.9" and far["notes"] == ""   # no pictures, no "View on myGMRS"
    with pytest.raises(mygmrs.GmrsError):
        mygmrs.parse_kml(b"Location,Name\n0,x\n")


@pytest.fixture
def two_accounts(monkeypatch):
    conn = repeater_db.get_connection()
    owner = users.owner_id(conn)
    with conn:
        conn.execute("INSERT OR IGNORE INTO users (username) VALUES ('alice')")
        alice = conn.execute("SELECT id FROM users WHERE username = 'alice'").fetchone()[0]
        for table in ("gmrs_repeaters",):   # each test starts with none
            conn.execute(f"DELETE FROM {table}")
    conn.close()

    def be(uid):
        monkeypatch.setattr(users, "for_request", lambda scope: uid)
    be(owner)
    return be, owner, alice


def put_kml(raw, state):
    return client.put("/api/data", params={"state": state}, content=raw)


def search(origin="", states=("Massachusetts", "New Hampshire")):
    return client.post("/api/search-gmrs", json={"locations": [{"city": "", "state": s} for s in states],
                                                 "origin": origin}).json()


def test_uploads_are_each_accounts_own_and_sort_nearest_first_across_states(two_accounts):
    be, owner, alice = two_accounts
    assert put_kml(MA, "MA").json() == {"kind": "mygmrs", "state": "Massachusetts", "saved": 2, "unusable": 1,
                                        "repeated": 0, "warning": ""}
    assert put_kml(NH, "New Hampshire").json()["saved"] == 1
    assert put_kml(MA, "").status_code == 400                  # the state must be known
    assert [g["name"] for g in search()["repeaters"]] == ["Far Town", "Near Hill", "Lake Top"]   # by state, then name
    near = search("FN42ma")["repeaters"]                        # a point near Boston: every state, nearest first
    assert [g["name"] for g in near] == ["Near Hill", "Lake Top", "Far Town"]
    assert all(g["distance_miles"] is not None for g in near)
    assert near[0]["link"] == "https://mygmrs.com/repeater/101"
    assert put_kml(kml(mark("Near Hill")), "MA").json()["saved"] == 1   # a new export replaces that state's
    assert len(search()["repeaters"]) == 2
    lists = {d["kind"]: d for d in client.get("/api/data").json()["lists"]}
    assert {s["state"] for s in lists["mygmrs"]["per_state"]} == {"Massachusetts", "New Hampshire"}

    be(alice)                                                   # alice sees none of them
    assert search() == {"repeaters": [], "missing_states": ["Massachusetts", "New Hampshire"]}
    assert "mygmrs" not in {d["kind"] for d in client.get("/api/data").json()["lists"]}
    put_kml(NH, "NH")
    assert client.delete("/api/data/mygmrs").json()["removed"] == 1     # only her own
    be(owner)
    assert len(search()["repeaters"]) == 2
    conn = repeater_db.get_connection()
    users.delete(conn, alice, owner)
    conn.close()


def generate(gmrs, **more):
    return client.post("/api/generate", json={
        "dmr_id": 3179879, "callsign": "KQ9I", "city": "", "state": "Massachusetts",
        "locations": [{"city": "", "state": "Massachusetts"}], "networks": [], "selected_repeaters": [],
        "hotspot_tg_ids": [], "selected_gmrs": gmrs, **more})


def ticked():
    return [{k: g[k] for k in ("name", "state", "rx_freq", "tx_freq", "rx_tone", "tx_tone", "access", "status",
                               "updated", "notes", "link")} for g in search("FN42ma")["repeaters"]]


@pytest.mark.parametrize("firmware", ["factory", "radiofoundry"])
def test_gmrs_needs_the_listen_only_confirmation_and_is_exported_completely(two_accounts, firmware):
    put_kml(MA, "MA")
    put_kml(NH, "NH")
    gmrs = ticked()
    r = generate(gmrs, firmware=firmware)
    assert r.status_code == 400 and "listening" in r.json()["detail"]
    r = generate(gmrs, firmware=firmware, gmrs_listen_only=True)
    assert r.status_code == 200
    z = zipfile.ZipFile(io.BytesIO(r.content))
    readme = next(z.read(n).decode() for n in z.namelist() if n.lower().startswith("readme"))
    assert "GMRS REPEATERS (from your own myGMRS.com exports): LISTEN ONLY" in readme
    assert "https://mygmrs.com/repeater/102" in readme and "Members Only (Paid)" in readme
    assert "GMRS repeaters: from the myGMRS.com exports you uploaded yourself." in readme
    files = " ".join(z.read(n).decode(errors="replace") for n in z.namelist())
    for text in ("Near Hill", "Lake Top", "Far Town", "467.6", "GMRS"):
        assert text in files
    if firmware == "factory":
        channels = z.read(next(n for n in z.namelist() if n.endswith("channels.csv"))).decode()
        far = next(line for line in channels.splitlines() if line.startswith("Far Town") or ",Far Town," in line)
        assert "462.675" in far and "467.675" in far and "D413N" in far   # both frequencies and the input tone


def test_digital_only_export_leaves_gmrs_out(two_accounts):
    put_kml(MA, "MA")
    r = generate(ticked(), export="digital", hotspot_tg_ids=[91])
    assert r.status_code == 200
    z = zipfile.ZipFile(io.BytesIO(r.content))
    assert not any("Near Hill" in z.read(n).decode(errors="replace") for n in z.namelist())


@pytest.mark.parametrize("firmware", ["factory", "wavex", "radiofoundry"])
def test_the_standard_gmrs_channels_come_with_one_tick_box(two_accounts, firmware):
    more = {"wavex_project": _project()} if firmware == "wavex" else {}
    r = generate([], gmrs_simplex=True, firmware=firmware, **more)
    assert r.status_code == 400 and "listening" in r.json()["detail"]   # the same listen-only confirmation
    r = generate([], gmrs_simplex=True, gmrs_listen_only=True, firmware=firmware, **more)
    assert r.status_code == 200, r.text
    z = zipfile.ZipFile(io.BytesIO(r.content))
    readme = next(z.read(n).decode() for n in z.namelist() if n.lower().startswith("readme"))
    assert "30 standard GMRS channels in zone GMRS Channels" in readme and "LISTEN ONLY" in readme
    if firmware == "wavex":
        import json
        proj = json.loads(z.read("wavex_project.json"))
        zone = next(zn for zn in proj["zones"] if zn["name"] == "GMRS Channels")
        recs = [proj["records"][m] for m in zone["members"]]
        assert [r["name"] for r in recs] == [f"GMRS {n}" for n in range(1, 23)] + [f"GMRS {n}R" for n in range(15, 23)]
        assert [r["rx"] for r in recs][:2] == [462562500, 462587500] and recs[7]["rx"] == 467562500
        assert recs[14]["rx"] == 462550000 and recs[21]["rx"] == 462725000
        assert all(r["rx"] == r["tx"] for r in recs[:22]) and all(r["rxTone"] == 0 and r["txTone"] == 0 for r in recs)
        assert all(r["tx"] - r["rx"] == 5000000 for r in recs[22:]) and recs[22]["rx"] == 462550000
        assert [r["wide"] for r in recs] == [True] * 7 + [False] * 7 + [True] * 16
    r = generate([], gmrs_simplex=True, gmrs_listen_only=True, export="digital", hotspot_tg_ids=[91], firmware=firmware, **more)
    assert r.status_code == 200 and not any(b"GMRS Channels" in z2 for z2 in
                                            (zipfile.ZipFile(io.BytesIO(r.content)).read(n) for n in zipfile.ZipFile(io.BytesIO(r.content)).namelist()))


def _project():
    from tests.test_radioreference import project
    return project()
