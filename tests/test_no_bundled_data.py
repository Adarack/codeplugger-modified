"""The program ships without repeater or talkgroup data and must work that way."""
import subprocess
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from codeplug import bm_talkgroups, brandmeister, repeater_db, users
from web.app import app

ROOT = Path(__file__).resolve().parent.parent
client = TestClient(app)
ILLINOIS = {"locations": [{"city": "", "state": "Illinois"}]}


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(repeater_db, "DB_PATH", tmp_path / "new" / "repeaters.db")
    monkeypatch.setattr(repeater_db.get_connection, "__defaults__", (tmp_path / "new" / "repeaters.db",))
    monkeypatch.setattr(bm_talkgroups, "_CSV_PATH", tmp_path / "tg.csv")
    return tmp_path


def test_no_data_files_in_repository():
    files = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True).stdout.splitlines()
    assert not [f for f in files if f.lower().endswith((".db", ".csv", ".kml", ".kmz", ".pdf", ".zip"))]


def test_database_is_outside_the_program():
    assert ROOT not in repeater_db.DB_PATH.parents


def test_analog_search_starts_empty_then_finds_what_was_added(data):
    assert client.post("/api/search-analog", json=ILLINOIS).json()["repeaters"] == []
    conn = repeater_db.get_connection()
    repeater_db.insert_repeater(conn, source="test", callsign="W9AAA", city="Town", state="Illinois",
                                rx_freq=146.76, tx_freq=146.16, ctcss_encode="107.2")
    conn.commit()
    conn.close()
    found = client.post("/api/search-analog", json=ILLINOIS).json()["repeaters"]
    assert [(r["callsign"], r["rx_freq"], r["ctcss_encode"]) for r in found] == [("W9AAA", 146.76, "107.2")]


def test_talkgroups_without_a_list(data):
    assert client.get("/api/hotspot-talkgroups").json()["groups"] == {}


def test_talkgroups_from_csv(data):
    (data / "tg.csv").write_text("Country,Talkgroup,Name\nGlobal,91,World-wide\nUS,3117,Illinois\nUS,4000,Disconnect\n")
    groups = client.get("/api/hotspot-talkgroups").json()["groups"]
    assert [t["id"] for t in groups["Wide Area"]] == [91]
    assert [t["id"] for t in groups["US States"]] == [3117]
    assert bm_talkgroups.load_tg_names() == {91: "World-wide", 3117: "Illinois", 4000: "Disconnect"}


def test_talkgroups_from_api(data, monkeypatch):
    names = {91: "World-wide", 3117: "Illinois", 31171: "Chicago", 2350: "UK Wide", 98006: "Sats"}
    monkeypatch.setattr(brandmeister, "get_all_talkgroups", lambda *a, **k: names)
    ids = {cat: [t["id"] for t in tgs] for cat, tgs in bm_talkgroups.load_catalog().items() if tgs}
    assert ids == {"Wide Area": [91], "US States": [3117], "US Regional": [31171], "Countries": [2350],
                   "Special Interest": [98006]}


def test_talkgroup_api_failure_is_not_fatal(data, monkeypatch):
    def fail(*a, **k):
        raise httpx.ConnectError("down")
    monkeypatch.setattr(brandmeister, "get_all_talkgroups", fail)
    assert client.get("/api/hotspot-talkgroups").json()["groups"] == {}


def test_talkgroups_are_listed_by_name(data):
    (data / "tg.csv").write_text("Country,Talkgroup,Name\nUS,3125,Massachusetts\nUS,3109,Connecticut\nUS,3133,new Hampshire\n")
    assert [t["name"] for t in client.get("/api/hotspot-talkgroups").json()["groups"]["US States"]] == [
        "Connecticut", "Massachusetts", "new Hampshire"]


def test_analog_search_says_when_repeaterbook_data_is_deleted_and_which_states_are_gone(data):
    """RepeaterBook's repeaters are kept 24 hours: the search says until when, and names states deleted since."""
    conn = repeater_db.get_connection()
    try:
        with conn:
            me = users.user_id()  # RepeaterBook's rows belong to the account that downloaded them
            conn.execute("INSERT INTO fetched_analog (callsign, city, state, rx_freq, tx_freq, imported_at, added_by) "
                         "VALUES ('W9AAA', 'Town', 'Illinois', 146.76, 146.16, datetime('now', '-2 hours'), ?)", (me,))
            conn.execute("INSERT INTO fetched_analog (callsign, city, state, rx_freq, tx_freq, added_by) "
                         "VALUES ('W9ZZZ', 'Town', 'Ohio', 146.76, 146.16, 999)")   # someone else's: not seen
        repeater_db.log_download(conn, me, "repeaterbook", "Illinois", True, now=repeater_db.time.time() - 7200)
        repeater_db.log_download(conn, me, "repeaterbook", "Indiana", True, now=repeater_db.time.time() - 25 * 3600)
        repeater_db.log_download(conn, me, "repeaterbook", "Iowa", True)  # just now, and RepeaterBook had none
    finally:
        conn.close()
    states = {"locations": [{"city": "", "state": s} for s in ("Illinois", "Indiana", "Iowa", "Ohio")]}
    answer = client.post("/api/search-analog", json=states).json()
    assert len(answer["repeaters"]) == 1
    now = repeater_db.time.time()
    assert set(answer["repeaterbook_until"]) == {"Illinois"}
    assert abs(answer["repeaterbook_until"]["Illinois"] - (now + 22 * 3600)) < 120
    assert set(answer["repeaterbook_expired"]) == {"Indiana"}  # not Iowa (none to delete) nor Ohio (never asked)
    assert abs(answer["repeaterbook_expired"]["Indiana"] - (now - 3600)) < 120
