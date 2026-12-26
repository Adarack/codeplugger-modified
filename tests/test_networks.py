"""TGIF's and SystemX's (FreeSTAR's) talkgroup lists, and the hotspot zones made from them."""
import csv
import io
import json
import zipfile
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from codeplug import csv_export, dmr_networks, repeater_db
from web.app import app

from test_wavex import REPEATERS, REQUEST, project

client = TestClient(app)

TGIF_CSV = "\ufeffTG Number,TG Name\n31665,TGIF The Mothership\n3125,NEDR - Massachusetts Statewide\n" \
           "7320507,Seven Digits\n4000,\nbad,Not a number\n31665,Again\n"
DIRECTORY = {
    "generated_at": "2026-12-26T00:08:35Z", "revision": "b705",
    "destinations": [
        {"id": "dmr:tg:3125", "mode": "dmr", "kind": "talkgroup", "key": "3125", "name": "Massachusetts State Wide"},
        {"id": "dmr:tg:3100", "mode": "dmr", "kind": "talkgroup", "key": "3100", "name": "USA Nationwide"},
        {"id": "dmr:tg:4000", "mode": "dmr", "kind": "talkgroup", "key": "4000", "name": "Disconnect"},
        {"id": "ysf:reflector:23426", "mode": "ysf", "kind": "reflector", "key": "23426", "name": "GB FreeSTAR",
         "hostname": "dvserver1.freestar.network", "port": 42024},
        {"id": "p25:talkgroup:2350", "mode": "p25", "kind": "talkgroup", "key": "2350", "name": "ChatterBOX"},
        {"id": "asl:node:1", "mode": "asl", "kind": "node", "key": "1", "name": "AllStar"},
    ],
}


@pytest.fixture(autouse=True)
def site(tmp_path, monkeypatch):
    monkeypatch.setattr(repeater_db.get_connection, "__defaults__", (tmp_path / "repeaters.db",))

    class Site:
        seen: list = []
        etag = '"b705"'
        tgif_status = 200

        def answer(self, request):
            if request.url.host == "api.tgif.network":
                return httpx.Response(self.tgif_status, text=TGIF_CSV, headers={"Retry-After": "600"})
            if request.url.host == "api.freestar.network":
                if request.headers.get("If-None-Match") == self.etag:
                    return httpx.Response(304)
                return httpx.Response(200, json=DIRECTORY, headers={"ETag": self.etag})
            return httpx.Response(404)
    fake = Site()
    fake.seen = []

    def handle(self, request):
        fake.seen.append(request)
        response = fake.answer(request)
        response.request = request
        return response
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    return fake


def fetch(service):
    resp = client.put(f"/api/fetch/{service}", json={})
    assert resp.status_code == 200, resp.text
    return resp.json()["messages"][0]


def later(monkeypatch, seconds):
    from codeplug import fetchers
    now = fetchers.time.time() + seconds
    monkeypatch.setattr(fetchers.time, "time", lambda: now)


def test_tgif_list_is_read_once_a_day_without_a_key(site, monkeypatch):
    message = fetch("tgif")
    assert not message["error"], message
    assert message["text"] == ("4 TGIF talkgroups saved (1 with 7-digit numbers, which a hotspot's dial plan "
                               "can't reach behind a prefix).")
    assert site.seen[0].headers["User-Agent"].startswith("CodePlugger-Modified/")
    assert "authorization" not in site.seen[0].headers
    lists = client.get("/api/network-talkgroups").json()
    assert lists["tgif"]["prefix"] == 5 and lists["tgif"]["download"] == "tgif"
    assert lists["tgif"]["talkgroups"] == [{"tg": 3125, "name": "NEDR - Massachusetts Statewide"},
                                           {"tg": 4000, "name": "4000"}, {"tg": 31665, "name": "TGIF The Mothership"},
                                           {"tg": 7320507, "name": "Seven Digits"}]
    again = fetch("tgif")
    assert not again["error"] and "less than a day ago" in again["text"] and len(site.seen) == 1
    later(monkeypatch, repeater_db.DAY + 60)
    assert not fetch("tgif")["error"] and len(site.seen) == 2


def test_a_refusal_keeps_tgifs_pause_and_changes_nothing(site, monkeypatch):
    site.tgif_status = 429
    message = fetch("tgif")
    assert message["error"] and "too many requests" in message["text"] and "Nothing was changed" in message["text"]
    assert "tgif" in client.get("/api/fetch-pauses").json()
    assert "tried again after" in fetch("tgif")["text"] and len(site.seen) == 1  # no request during the pause
    assert client.get("/api/network-talkgroups").json()["tgif"]["talkgroups"] == []


def test_freestar_directory_fills_systemx_and_the_reflector_tabs(site, monkeypatch):
    message = fetch("freestar")
    assert message["text"] == ("3 SystemX talkgroups saved from FreeSTAR, and 2 NXDN, P25, YSF and M17 destinations "
                               "for the reflector tabs."), message
    sx = client.get("/api/network-talkgroups").json()["systemx"]
    assert sx["prefix"] == 4 and sx["download"] == "freestar" and [t["tg"] for t in sx["talkgroups"]] == [3100, 3125, 4000]
    lists = client.get("/api/reflectors").json()["lists"]
    assert lists["ysf"] == [{"designator": "23426", "name": "GB FreeSTAR", "country": "", "sponsor": "FreeSTAR",
                             "description": "FreeSTAR YSF reflector on dvserver1.freestar.network"}]
    assert lists["p25"][0]["designator"] == "2350"
    # The next day FreeSTAR is asked with the ETag, and a 304 keeps what was saved
    later(monkeypatch, repeater_db.DAY + 60)
    message = fetch("freestar")
    assert site.seen[-1].headers["If-None-Match"] == '"b705"'
    assert message["text"] == "FreeSTAR's directory hasn't changed: the 3 SystemX talkgroups saved are current."
    assert len(client.get("/api/network-talkgroups").json()["systemx"]["talkgroups"]) == 3


def test_dvref_reflectors_win_over_freestars_with_the_same_number(site):
    conn = repeater_db.get_connection()
    try:
        repeater_db.save_network_list(conn, "freestar_reflectors", {"ysf": [
            {"designator": "23426", "name": "FreeSTAR's", "sponsor": "FreeSTAR"},
            {"designator": "23501", "name": "ChatterBOX", "sponsor": "FreeSTAR"}]})
        with conn:
            conn.execute("INSERT INTO dvref_data VALUES ('reflectors', ?)",
                         (json.dumps({"ysf": [{"designator": "23426", "name": "DVRef's"}]}),))
    finally:
        conn.close()
    ysf = client.get("/api/reflectors").json()["lists"]["ysf"]
    assert [(r["designator"], r["name"]) for r in ysf] == [("23426", "DVRef's"), ("23501", "ChatterBOX")]


def generate(**changes):
    with patch("web.app._repeaters_in", return_value=REPEATERS):
        resp = client.post("/api/generate", json={**REQUEST, **changes})
    assert resp.status_code == 200, resp.text
    return zipfile.ZipFile(io.BytesIO(resp.content))


def rows(zf, name):
    return list(csv.DictReader(io.StringIO(zf.read(name).decode("utf-8"))))


def test_ticked_talkgroups_on_other_networks_become_hotspot_zones_dialled_with_their_prefix(site):
    fetch("tgif"), fetch("freestar")
    zf = generate(network_tgs={"tgif": [31665, 3125, 7320507], "systemx": [3125]},
                  hotspot_freq=439.755, hotspot_tx_freq=434.755)
    zones = {r["Zone Name"]: r["Channel Members"].split("|") for r in rows(zf, "zones.csv")}
    assert zones["HS TGIF"] == ["TGIF Mothership", "TGIF NEDR MA", "TGIF Disc"]
    assert zones["HS SystemX"] == ["SX MA State Wide", "SX Disc"]
    groups = {r["Name"]: r for r in rows(zf, "talk_groups.csv")}
    assert groups["TGIF Mothership"]["ID"] == "5031665" and groups["TGIF NEDR MA"]["ID"] == "5003125"
    assert groups["TGIF Disc"]["ID"] == "5004000" and groups["SX Disc"]["ID"] == "4004000"
    assert groups["SX MA State Wide"]["ID"] == "4003125"
    chans = {r["Channel Name"]: r for r in rows(zf, "channels.csv")}
    for name in zones["HS TGIF"] + zones["HS SystemX"]:
        assert (chans[name]["RX Frequency[MHz]"], chans[name]["TX Frequency[MHz]"]) == ("439.75500", "434.75500")
        assert chans[name]["TX Contact"] == name
    readme = zf.read("README.txt").decode()
    assert "HS TGIF: 2 TGIF talkgroups for the hotspot, dialled with 5 in front (talkgroup 3100 is 5003100)." in readme
    assert "1 talkgroups on other networks were left out" in readme
    assert "TGIF Network's public talkgroup list" in readme and "FreeSTAR Network API (GPL-3.0-or-later)" in readme


def test_a_blank_prefix_dials_the_networks_own_numbers(site):
    fetch("tgif")
    zf = generate(network_tgs={"tgif": [31665, 7320507]}, network_prefix={"tgif": None})
    ids = {r["ID"] for r in rows(zf, "talk_groups.csv")}
    assert {"31665", "7320507", "4000"} <= ids and not any(i.startswith("50") and len(i) == 7 for i in ids)
    assert "left out" not in zf.read("README.txt").decode()


def test_other_networks_alone_are_enough_and_reach_wavex_with_their_names(site):
    fetch("tgif")
    with patch("web.app._repeaters_in", return_value=REPEATERS):
        resp = client.post("/api/generate", json={**REQUEST, "selected_repeaters": [], "hotspot_tg_ids": [],
                                                  "manual_hotspot_tgs": [], "selected_analog": [],
                                                  "network_tgs": {"tgif": [31665]}, "firmware": "wavex",
                                                  "wavex_project": project()})
    assert resp.status_code == 200, resp.text
    out = json.loads(zipfile.ZipFile(io.BytesIO(resp.content)).read("wavex_project.json"))
    names = {(t["type"], t["number"]): t["name"] for t in out["talkgroupNames"]}
    assert names[("DMR", 5031665)].startswith("Mothers")  # the network is left out, as for BrandMeister's
    zone, = [z for z in out["zones"] if z["name"] == "HS TGIF"]
    assert [out["records"][i]["tg"] for i in zone["members"]] == [5031665, 5004000]


def test_network_choices_are_checked(site):
    bad = client.post("/api/generate", json={**REQUEST, "network_prefix": {"tgif": 12}})
    assert bad.status_code == 422
    assert client.post("/api/generate", json={**REQUEST, "network_tgs": {"dplus": [1]}}).status_code == 422


def test_dialled_numbers():
    assert dmr_networks.dialled("tgif", 31665, 5) == 5031665
    assert dmr_networks.dialled("tgif", 7320507, 5) is None
    assert dmr_networks.dialled("tgif", 7320507, None) == 7320507
    with pytest.raises(dmr_networks.NetworkListError):
        dmr_networks.parse_tgif("TG Number,TG Name\n")
    with pytest.raises(dmr_networks.NetworkListError):
        dmr_networks.parse_freestar({"destinations": []})
    assert csv_export._without_network("TGIF Mothership") == "Mothership"


def test_blank_prefixes_saved_by_the_first_page_are_forgotten_once(site):
    """The first TGIF/SystemX page saved "" for a tab never opened, which dialled SystemX without its 4."""
    conn = repeater_db.get_connection()
    try:
        uid = conn.execute("INSERT INTO users (username) VALUES ('ham')").lastrowid
        conn.execute("INSERT INTO user_settings VALUES (?, 'selections', ?)", (uid, json.dumps(
            {"network_tgs": {"systemx": [3100]}, "network_prefix": {"tgif": "5", "systemx": ""}})))
        conn.commit()
        with conn:
            conn.execute("DELETE FROM migrations WHERE name = 'forget-unshown-blank-network-prefixes'")
    finally:
        conn.close()
    conn = repeater_db.get_connection()  # opening runs it
    try:
        saved = json.loads(conn.execute("SELECT value FROM user_settings WHERE name = 'selections'").fetchone()[0])
        assert saved["network_prefix"] == {"tgif": "5"} and saved["network_tgs"] == {"systemx": [3100]}
        assert repeater_db.forget_blank_network_prefixes(conn) == 0
    finally:
        conn.close()


def test_state_names_are_coded_on_other_networks_whatever_their_number(site):
    conn = repeater_db.get_connection()
    try:
        repeater_db.save_network_list(conn, "tgif", [[1998, "Massachusetts State Wide"], [132, "Connecticut"]])
    finally:
        conn.close()
    zf = generate(network_tgs={"tgif": [1998, 132]}, name_length=14)
    zones = {r["Zone Name"]: r["Channel Members"].split("|") for r in rows(zf, "zones.csv")}
    assert zones["HS TGIF"][0] == "TGIF MA State" and zones["HS TGIF"][-1] == "TGIF Disc"  # was "TGIF Massachus"
