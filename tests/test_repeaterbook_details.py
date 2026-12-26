"""RepeaterBook's details of each repeater (receive tone, use, landmark, emergency flags, nodes, notes, last update, its
page): kept from the same download, shown in the tables and written to the README, deleted with it after 24 hours."""
import io
import json
import zipfile

from codeplug import repeater_db
from codeplug.user_lists import repeaterbook_details, repeaterbook_link
from tests.test_api_keys import book, client, fetch, pages, save, site  # noqa: F401  (site is a fixture)

FULL = {"TSQ": "100.0", "Use": "CLOSED", "Landmark": "Mount Snow", "Notes": "Linked to the NE network",
        "Last Update": "2025-03-04", "Rptr ID": "1234", "State ID": "50", "ARES": "Yes", "RACES": "No",
        "SKYWARN": "Yes", "CANWARN": "", "Emergency Power": "Yes", "EchoLink Node": "123456", "AllStar Node": "0",
        "IRLP Node": "4567", "Wires Node": ""}


def test_details_keep_only_what_is_listed():
    d = repeaterbook_details(book(**FULL))
    assert d == {"rx_tone": "100.0", "use": "CLOSED", "landmark": "Mount Snow", "notes": "Linked to the NE network",
                 "last_update": "2025-03-04", "rb_id": "1234", "rb_state_id": "50",
                 "emcomm": ["ARES", "SKYWARN", "Emergency power"], "nodes": {"EchoLink": "123456", "IRLP": "4567"}}
    assert repeaterbook_details(book()) == {}
    assert repeaterbook_link(d) == "https://www.repeaterbook.com/repeaters/details.php?state_id=50&ID=1234"
    assert repeaterbook_link({"rb_id": "x", "rb_state_id": "50"}) == ""


def test_details_are_shown_and_exported(site):
    site.answer = pages(book(**FULL), book(Callsign="W1OPN", Frequency="147.00000", **{"Input Freq": "147.60000",
                                                                                         "Use": "OPEN", "TSQ": "123.0"}))
    save("repeaterbook", "rbuapp_x")
    fetch("repeaterbook")
    got = {r["callsign"]: r for r in client.post("/api/search-analog",
                                                   json={"locations": [{"city": "", "state": "Vermont"}]}).json()["repeaters"]}
    closed, open_ = got["W1AAA"], got["W1OPN"]
    assert closed["details"]["emcomm"] == ["ARES", "SKYWARN", "Emergency power"] and closed["link"].endswith("ID=1234")
    assert (closed["selected"], open_["selected"]) == (False, True)       # closed and private start unticked

    pick = lambda r, tone: {"name": r["name"], "callsign": r["callsign"], "rx_freq": r["rx_freq"], "tx_freq": r["tx_freq"],
                            "ctcss_encode": r["ctcss_encode"], "ctcss_decode": tone, "state": "Vermont", "town": "Town",
                            "from_repeaterbook": True, "details": r["details"]}
    resp = client.post("/api/generate", json={
        "dmr_id": 3100000, "callsign": "W1ME", "city": "", "state": "Vermont", "locations": [{"city": "", "state": "Vermont"}],
        "networks": [], "selected_repeaters": [], "hotspot_tg_ids": [], "export": "analog", "power": "High", "country": "United States",
        "selected_analog": [pick(closed, closed["details"]["rx_tone"]), pick(open_, "None")]})
    assert resp.status_code == 200, resp.text
    zf = zipfile.ZipFile(io.BytesIO(resp.content))
    readme = zf.read("README.txt").decode()
    section = readme.split("REPEATER DETAILS (Data courtesy of RepeaterBook.com)")[1].split("CREDITS")[0]
    assert "W1AAA FM 146.9400 Town, Vermont: at Mount Snow; Closed; sends tone 100.0; ARES, SKYWARN, Emergency power" in section
    assert "EchoLink 123456, IRLP 4567; listing updated 2025-03-04" in section and "Notes: Linked" in section
    assert "details.php?state_id=50&ID=1234" in section and "W1OPN FM 147.0000 Town, Vermont: Open; sends tone 123.0" in section
    channels = zf.read(next(n for n in zf.namelist() if n.lower().startswith("channel"))).decode()
    assert any("100.0" in line for line in channels.splitlines() if "146.94" in line)   # tone squelch where chosen


def test_bad_receive_tone_is_refused():
    resp = client.post("/api/generate", json={
        "dmr_id": 3100000, "callsign": "W1ME", "city": "", "state": "Vermont", "locations": [], "networks": [],
        "selected_repeaters": [], "hotspot_tg_ids": [], "export": "analog", "selected_analog": [
            {"name": "x", "callsign": "W1X", "rx_freq": 146.94, "tx_freq": 146.34, "ctcss_encode": "None",
             "ctcss_decode": "<script>"}]})
    assert resp.status_code == 422


def test_details_are_deleted_with_the_repeaters(site):
    site.answer = pages(book(**FULL))
    save("repeaterbook", "rbuapp_x")
    fetch("repeaterbook")
    conn = repeater_db.get_connection()
    assert json.loads(conn.execute("SELECT details FROM fetched_analog").fetchone()[0])["landmark"] == "Mount Snow"
    with conn:
        conn.execute("UPDATE fetched_analog SET imported_at = datetime('now', '-25 hours')")
    conn.close()
    conn = repeater_db.get_connection()
    assert conn.execute("SELECT COUNT(*) FROM fetched_analog").fetchone()[0] == 0
    conn.close()
