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
