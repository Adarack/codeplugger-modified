"""Errors say what failed and why, never a key. Nothing here leaves this computer."""
import json

import httpx
import pytest

from codeplug.fetchers import explain

REQUEST = httpx.Request("GET", "https://example.org/api/v2/thing/?key=secret-in-query")


def status(code, headers=None):
    return httpx.HTTPStatusError("x", request=REQUEST, response=httpx.Response(code, headers=headers, request=REQUEST))


@pytest.mark.parametrize("error, text", [
    (status(404), "Site has nothing at /api/v2/thing/ (HTTP 404): it may have moved or been switched off."),
    (status(403), "Site refused the request (HTTP 403) for /api/v2/thing/. Check your key and what your account allows."),
    (status(503), "Site had a problem on its side (HTTP 503) for /api/v2/thing/. Try again later."),
    (status(418), "Site answered with HTTP 418 for /api/v2/thing/."),
    (status(429, {"Retry-After": "60"}), "Site says there were too many requests. Try again in 60 seconds."),
    (httpx.ReadTimeout("timed out", request=REQUEST), "Site didn't answer in time (/api/v2/thing/). Try again later."),
    (httpx.ConnectError("[Errno -2] Name or service not known", request=REQUEST),
     "Site could not be reached: its address couldn't be looked up from the server (DNS)."),
    (httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed", request=REQUEST),
     "Site could not be reached: the secure connection failed (certificate or TLS problem)."),
    (httpx.ConnectError("[Errno 111] Connection refused", request=REQUEST),
     "Site could not be reached: it refused the connection."),
    (httpx.RemoteProtocolError("Server disconnected", request=REQUEST),
     "Site closed the connection before it finished answering. Try again later."),
    (json.JSONDecodeError("Expecting value", "<html>", 0),
     "Site sent data this app could not read: it wasn't valid JSON."),
    (ValueError("rptrs.json isn't a repeater list (no records with a callsign)"),
     "Site sent data this app could not read: rptrs.json isn't a repeater list (no records with a callsign)."),
    (KeyError("data"), "Site sent data in a layout this app doesn't expect (KeyError: 'data')."),
])
def test_each_failure_is_named(error, text):
    assert explain("Site", error) == text
    assert "secret" not in explain("Site", error)   # a query string is never shown


# --- The server: every failure reaches the page as words ---
import io
import sqlite3
import zipfile
from unittest.mock import patch

from fastapi.testclient import TestClient

from codeplug import brandmeister, keys, repeater_db
from codeplug.models import Repeater
from web import app as web_app

client = TestClient(web_app.app, raise_server_exceptions=False)
GENERATE = {"dmr_id": 3179879, "callsign": "KQ9I", "city": "Chicago", "state": "Illinois",
            "locations": [{"city": "Chicago", "state": "Illinois"}], "networks": ["BrandMeister"],
            "selected_repeaters": ["W9XYZ:442.06250:447.06250:1:Illinois:Chicago"], "hotspot_tg_ids": [],
            "selected_analog": [], "hotspot_freq": 433.55, "power": "Low", "country": "United States"}


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(repeater_db.get_connection, "__defaults__", (tmp_path / "repeaters.db",))
    monkeypatch.setattr(keys, "KEYS_PATH", tmp_path / "keys.json")
    monkeypatch.setattr(keys, "SECRET_PATH", tmp_path / "secret.key")


def test_an_unexpected_failure_is_named_and_logged(isolated, capsys):
    with patch("web.app.reflectors", side_effect=RuntimeError("boom")), \
         patch("web.app._all_reflectors", side_effect=RuntimeError("boom")):
        r = client.get("/api/reflectors")
    assert r.status_code == 500
    assert r.json()["detail"] == ("Something went wrong on the server while handling /api/reflectors (RuntimeError). "
                                  "The details are in the server's log; please report it.")
    assert "Traceback" in capsys.readouterr().err


def test_a_refused_field_is_named(isolated):
    r = client.post("/api/generate", json={**GENERATE, "firmware": "nope", "hotspot_freq": "x"})
    assert r.status_code == 422
    detail = r.json()["detail"]
    assert isinstance(detail, str) and detail.startswith("Not accepted. ")
    assert "firmware: " in detail and "hotspot freq: " in detail


def test_a_site_failure_names_the_site_not_radioid(isolated):
    def down(*a, **k):
        raise httpx.ConnectError("[Errno 111] Connection refused",
                                 request=httpx.Request("GET", "https://api.tgif.network/dmr/talkgroups/csv"))
    with patch("web.app._all_reflectors", side_effect=down):
        r = client.get("/api/reflectors")
    assert r.status_code == 502 and r.json()["detail"] == "TGIF could not be reached: it refused the connection."


def test_brandmeister_failures_reach_the_page_and_the_readme(isolated, monkeypatch):
    rep = Repeater(callsign="W9XYZ", city="Chicago", state="Illinois", country="United States", rx_freq=442.0625,
                   offset=5.0, color_code=1, network="BrandMeister", status="on-air", talkgroups=[])
    monkeypatch.setattr(brandmeister, "_load_api_key", lambda: "k")
    monkeypatch.setattr(brandmeister, "get_all_talkgroups", lambda *a, **k: {})
    monkeypatch.setattr(brandmeister, "get_all_devices", lambda *a, **k: [{"id": 1, "callsign": "W9XYZ"}])
    monkeypatch.setattr(brandmeister, "build_repeater_index", lambda d: {"W9XYZ": d})
    monkeypatch.setattr(brandmeister, "get_repeater_records", lambda c, i: i.get(c, []))

    def down(*a, **k):
        req = httpx.Request("GET", "https://api.brandmeister.network/v2/device/1/talkgroup/")
        raise httpx.HTTPStatusError("x", request=req, response=httpx.Response(503, request=req))
    monkeypatch.setattr(brandmeister, "get_device_talkgroups", down)
    with patch("web.app._repeaters_in", return_value=[rep]):
        r = client.post("/api/generate", json=GENERATE)
    assert r.status_code == 200, r.text
    problems = json.loads(r.headers["X-Codeplug-Problems"])
    assert problems == ["W9XYZ's BrandMeister talkgroups couldn't be read: BrandMeister had a problem on its side "
                        "(HTTP 503) for /v2/device/1/talkgroup/. Try again later. Its channels have no talkgroups."]
    readme = next(n for n in zipfile.ZipFile(io.BytesIO(r.content)).namelist() if "README" in n.upper())
    assert problems[0] in zipfile.ZipFile(io.BytesIO(r.content)).read(readme).decode()


def test_a_broken_database_is_said_not_shown_as_no_repeaters(isolated, monkeypatch):
    def broken(*a, **k):
        raise sqlite3.DatabaseError("database disk image is malformed")
    monkeypatch.setattr(repeater_db, "search_analog", broken)
    r = client.post("/api/search-analog", json={"locations": [{"city": "", "state": "Illinois"}]})
    assert r.status_code == 500
    assert r.json()["detail"].startswith("The saved repeater list couldn't be read (database disk image is malformed).")


def test_a_bad_key_says_why(isolated):
    r = client.put("/api/keys/radioid", json={"key": "abc def"})
    assert r.status_code == 400 and r.json()["detail"].startswith("That key has spaces or characters a key can't have.")
    r = client.put("/api/keys/radioid", json={"key": "x" * 5000})
    assert r.status_code == 422 and r.json()["detail"].startswith("Not accepted. key: ")


def test_unknown_service_and_state_are_named(isolated):
    r = client.put("/api/fetch/wpsd", json={})
    assert r.status_code == 404 and r.json()["detail"].startswith("'wpsd' isn't a download this app has. Downloads: ")
    r = client.put("/api/fetch/repeaterbook", json={"states": ["Atlantis"]})
    assert r.json()["detail"] == "Not a state or province this app knows: Atlantis."


def _pick(*reps):
    """The generate request with these repeaters selected, as the page names them."""
    return {**GENERATE, "locations": [{"city": "", "state": "Illinois"}], "selected_repeaters": [
        f"{r.callsign}:{r.rx_freq:.5f}:{r.tx_freq:.5f}:{r.color_code}:{r.state}:{r.city}" for r in reps]}


def _bm_site(monkeypatch, devices, answers):
    monkeypatch.setattr(brandmeister, "_load_api_key", lambda: "")
    monkeypatch.setattr(brandmeister, "get_all_talkgroups", lambda *a, **k: {31093: "PVRA"})
    monkeypatch.setattr(brandmeister, "get_all_devices", lambda *a, **k: devices)
    asked = []

    def device_talkgroups(dev_id, key="", **k):
        asked.append(dev_id)
        return answers[dev_id]
    monkeypatch.setattr(brandmeister, "get_device_talkgroups", device_talkgroups)
    return asked


def test_brandmeister_talkgroups_come_before_radioids(isolated, monkeypatch):
    """AA1HD Vernon 440.8625: RadioID's old list (1, 3) is replaced by BrandMeister's own settings. W1HDN's other
    repeater, on another frequency, isn't BrandMeister's device, so it keeps RadioID's list."""
    from codeplug.models import Talkgroup
    old = [Talkgroup(id=1, timeslot=1, description=""), Talkgroup(id=3, timeslot=1, description="")]
    vernon = Repeater(callsign="AA1HD", city="Vernon", state="Illinois", country="United States", rx_freq=440.8625,
                      offset=5.0, color_code=1, network="PVRA", status="on-air", talkgroups=list(old))
    other = Repeater(callsign="AA1HD", city="Somewhere", state="Illinois", country="United States", rx_freq=442.0,
                     offset=5.0, color_code=1, network="Brandmeister", status="on-air", talkgroups=list(old))
    devices = [{"id": 310949, "callsign": "AA1HD", "tx": "440.8625", "rx": "445.8625"}]
    asked = _bm_site(monkeypatch, devices, {310949: [{"talkgroup": 31093, "slot": 2}, {"talkgroup": 3100, "slot": 1},
                                                     {"talkgroup": "x"}, {"talkgroup": 9, "slot": 7}]})
    seen = {}
    real_build = __import__("codeplug.builder", fromlist=["CodeplugBuilder"]).CodeplugBuilder.build

    def build(self, reps):
        seen.update({r.rx_freq: [(t.id, t.timeslot) for t in r.talkgroups] for r in reps})
        return real_build(self, reps)
    monkeypatch.setattr("codeplug.builder.CodeplugBuilder.build", build)
    with patch("web.app._repeaters_in", return_value=[vernon, other]):
        r = client.post("/api/generate", json=_pick(vernon, other))
    assert r.status_code == 200, r.text
    assert asked == [310949]
    assert seen[440.8625] == [(31093, 2), (3100, 1), (9, 2)]
    assert seen[442.0] == [(1, 1), (3, 1)]


def test_radioids_talkgroups_stay_when_brandmeister_has_none_or_fails(isolated, monkeypatch):
    from codeplug.models import Talkgroup
    old = [Talkgroup(id=1, timeslot=1, description="")]
    a = Repeater(callsign="W1AAA", city="A", state="Illinois", country="United States", rx_freq=441.0,
                 offset=5.0, color_code=1, network="BrandMeister", status="on-air", talkgroups=list(old))
    b = Repeater(callsign="W1BBB", city="B", state="Illinois", country="United States", rx_freq=442.0,
                 offset=5.0, color_code=1, network="BrandMeister", status="on-air", talkgroups=list(old))
    c = Repeater(callsign="W1CCC", city="C", state="Illinois", country="United States", rx_freq=443.0,
                 offset=5.0, color_code=1, network="BrandMeister", status="on-air", talkgroups=list(old))
    devices = [{"id": 1, "callsign": "W1AAA", "tx": "441.0"}, {"id": 2, "callsign": "W1BBB", "tx": "442.0"},
               {"id": 3, "callsign": "W1CCC", "tx": "443.0"}]

    def down():
        req = httpx.Request("GET", "https://api.brandmeister.network/v2/device/2/talkgroup/")
        raise httpx.HTTPStatusError("x", request=req, response=httpx.Response(503, request=req))
    answers = {1: []}
    asked = _bm_site(monkeypatch, devices, answers)
    monkeypatch.setattr(brandmeister, "get_device_talkgroups",
                        lambda d, k="", **kw: (asked.append(d), down() if d == 2 else answers[d])[1])
    with patch("web.app._repeaters_in", return_value=[a, b, c]):
        r = client.post("/api/generate", json=_pick(a, b, c))
    assert r.status_code == 200, r.text
    assert asked == [1, 2]
    assert json.loads(r.headers["X-Codeplug-Problems"]) == [
        "W1BBB's BrandMeister talkgroups couldn't be read: BrandMeister had a problem on its side (HTTP 503) for "
        "/v2/device/2/talkgroup/. Try again later. It keeps RadioID's talkgroups.",
        "1 more BrandMeister repeaters weren't asked after that, so they keep RadioID's talkgroups where it had them "
        "(W1CCC)."]
    assert [t.id for t in a.talkgroups] == [1] and [t.id for t in c.talkgroups] == [1]


def test_search_shows_where_talkgroups_come_from_and_brandmeister_only_repeaters(isolated, monkeypatch):
    from codeplug.models import Talkgroup
    radioid_rep = Repeater(callsign="W9AAA", city="Chicago", state="Illinois", country="United States",
                           rx_freq=442.1, offset=5.0, color_code=1, network="BrandMeister", status="on-air",
                           talkgroups=[Talkgroup(id=1, timeslot=1, description="")])
    bm_rep = Repeater(callsign="W9BBB", city="Chicago", state="Illinois", country="United States", rx_freq=442.2,
                      offset=5.0, color_code=1, network="BrandMeister", status="on-air",
                      talkgroups=[Talkgroup(id=1, timeslot=1, description="")])
    devices = [{"id": 311111, "callsign": "W9BBB Chicago", "tx": "442.2000", "rx": "447.2000", "status": 3,
                "city": "Chicago, IL", "colorcode": 1},
               {"id": 312222, "callsign": "W9CCC-R", "tx": "443.3000", "rx": "448.3000", "status": 3, "colorcode": 3,
                "city": "OAK PARK,IL", "lat": 50, "lng": -3},
               {"id": 3123456, "callsign": "W9HOT", "tx": "438.8000", "rx": "433.8000", "status": 3, "colorcode": 1,
                "city": "Oak Park, IL"},   # a split-frequency hotspot: 7-digit ID
               {"id": 724033, "callsign": "PR8AAA", "tx": "439.7500", "rx": "434.7500", "status": 3, "colorcode": 1,
                "city": "Sao Luis, IL"},   # another country's repeater
               {"id": 313333, "callsign": "W9DDD", "tx": "443.4000", "rx": "448.4000", "status": 4, "colorcode": 3,
                "city": "Oak Park, IL"},   # not linked: left out
               {"id": 314444, "callsign": "W9EEE", "tx": "443.5000", "rx": "448.5000", "status": 3, "colorcode": 3,
                "city": "Gary, IN"}]       # another state
    monkeypatch.setattr(brandmeister, "_load_api_key", lambda: "")
    monkeypatch.setattr(brandmeister, "get_all_devices", lambda *a, **k: devices)
    monkeypatch.setattr(brandmeister, "cached_device_talkgroups",
                        lambda d, **k: [{"talkgroup": 31093, "slot": 2}] if d == 311111 else None)
    with patch("web.app._repeaters_in", return_value=[radioid_rep, bm_rep]):
        found = client.post("/api/search-repeaters", json={"locations": [{"city": "", "state": "Illinois"}]}).json()
    rows = {r["callsign"]: r for r in found["repeaters"]}
    assert set(rows) == {"W9AAA", "W9BBB", "W9CCC"}
    assert (rows["W9AAA"]["tg_source"], rows["W9AAA"]["bm_verified"], rows["W9AAA"]["bm_later"]) == ("RadioID", False, False)
    assert (rows["W9BBB"]["tg_source"], rows["W9BBB"]["timeslot_summary"], rows["W9BBB"]["bm_verified"]) == \
        ("BrandMeister", "TS2:31093", True)
    c = rows["W9CCC"]
    assert (c["listed_by"], c["city"], c["color_code"], c["tg_source"], c["bm_later"], c["selected"]) == \
        ("BrandMeister", "Oak Park", 3, "", True, False)
    assert abs(c["tx_freq"] - 448.3) < 1e-6


def test_the_readme_says_where_talkgroups_came_from(isolated, monkeypatch):
    rep = Repeater(callsign="W9XYZ", city="Chicago", state="Illinois", country="United States", rx_freq=442.0625,
                   offset=5.0, color_code=1, network="BrandMeister", status="on-air", talkgroups=[])
    monkeypatch.setattr(brandmeister, "get_all_devices", lambda *a, **k: [])
    with patch("web.app._repeaters_in", return_value=[rep]):
        r = client.post("/api/generate", json=GENERATE)
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    readme = zf.read(next(n for n in zf.namelist() if "README" in n.upper())).decode()
    assert ("Where each repeater's talkgroups came from. none known (network defaults): W9XYZ Chicago 442.062"
            in readme)


def test_check_only_says_what_wont_fit_and_downloads_nothing(isolated, monkeypatch):
    from codeplug.models import Codeplug
    rep = Repeater(callsign="W9XYZ", city="Chicago", state="Illinois", country="United States", rx_freq=442.0625,
                   offset=5.0, color_code=1, network="BrandMeister", status="on-air", talkgroups=[])
    monkeypatch.setattr(brandmeister, "get_all_devices", lambda *a, **k: [])
    monkeypatch.setattr(Codeplug, "MAX_CHANNELS", 1)
    with patch("web.app._repeaters_in", return_value=[rep]):
        r = client.post("/api/generate", json={**GENERATE, "check_only": True, "keep_copy": True})
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/json")
    body = r.json()
    assert body["channels"] > 1
    assert body["limits"] == [f"{body['channels']} channels: the factory CPS holds 1, so its import may stop or "
                              "leave the rest out."]
    conn = repeater_db.get_connection()
    try:
        assert conn.execute("SELECT COUNT(*) FROM codeplug_history").fetchone()[0] == 0  # nothing recorded
    finally:
        conn.close()
    assert client.get("/api/files").json().get("files", []) == []
