"""API keys and downloads. No request leaves this computer: every site is faked."""
import json
import csv
import io
import sqlite3
import stat

import httpx
import pathlib

import pytest
from fastapi.testclient import TestClient

from codeplug import brandmeister, keys, radioid as radioid_files, repeater_db
from codeplug import fetchers, users
from codeplug.defaults import network_prefix
from web.app import app

client = TestClient(app)
STATES = {"states": ["Vermont"]}
UA = "CodePluggerModified/1.0 (+https://github.com/Adarack/codeplugger-modified; admin@adarack.net)"


@pytest.fixture(autouse=True)
def site(tmp_path, monkeypatch):
    """Fake internet. Set .answer to a function of the request; .seen records requests."""
    monkeypatch.setattr(repeater_db.get_connection, "__defaults__", (tmp_path / "repeaters.db",))
    monkeypatch.setattr(keys, "KEYS_PATH", tmp_path / "data" / "keys.json")
    monkeypatch.setattr(keys, "SECRET_PATH", tmp_path / "data" / "secret.key")
    monkeypatch.setattr(radioid_files, "CACHE_DIR", tmp_path / "radioid-files")
    monkeypatch.setattr(radioid_files, "VERSIONS", tmp_path / "radioid-versions.json")
    monkeypatch.setattr(brandmeister, "_DEVICES_CACHE", tmp_path / "devices.json")
    monkeypatch.setattr(brandmeister, "_TALKGROUPS_CACHE", tmp_path / "talkgroups.json")

    class Site:
        seen = []
        answer = staticmethod(lambda request: httpx.Response(500))
    fake = Site()
    fake.seen = []

    def handle(self, request):
        fake.seen.append(request)
        response = fake.answer(request)
        response.request = request
        return response
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    return fake


def radioid(**changes):
    row = {"callsign": "W1EEE", "city": "Far", "state": "Vermont", "country": "United States", "frequency": "441.00000",
           "offset": "+5.000", "color_code": 2, "ipsc_network": "NEDECN", "status": "ACTIVE",
           "talkgroups": [{"talkgroup": 8802, "timeslot": 2, "description": "Region"}], **changes}
    return row


def pages(*rows):
    return lambda request: httpx.Response(200, json={"page": 1, "pages": 1, "count": len(rows), "results": list(rows)})


PEOPLE = ("RADIO_ID,CALLSIGN,FIRST_NAME,LAST_NAME,CITY,STATE,COUNTRY\n"
          "1234567,W1ZZZ,José,\"Long, Name Of Someone\",Town,Vermont,United States\n"
          "1234568,W1YYY,Al,,Lake,Maine,United States\n"
          "1234569,VE1ZZZ,Bo,,Town,Vermont,Canada\n"
          "x,W1BAD,Bad,,Town,Vermont,United States\n")


NXDN_PEOPLE = "RADIO_ID,CALLSIGN,FIRST_NAME,LAST_NAME,CITY,STATE,COUNTRY\r\n12345,W1ZZZ,José,Long,Town,Vermont,United States\r\n"


def files(*rows, people=PEOPLE, nxdn=NXDN_PEOPLE, other=None):
    """RadioID's daily files: the DMR and NXDN user lists, the DMR repeaters and (other: name -> rows) the other modes'
    repeater lists, which are missing (404) unless given."""
    other = other or {}
    def answer(request):
        name = request.url.path.rsplit("/", 1)[-1]
        if name == "user.csv":
            return httpx.Response(200, text=people)
        if name == "nxdn.csv":
            return httpx.Response(200, text=nxdn)
        if name in radioid_files.OTHER_REPEATERS.values():
            return httpx.Response(200, json={"rptrs": other[name]}) if name in other else httpx.Response(404)
        return httpx.Response(200, json={"rptrs": list(rows)})
    return answer


def book(**changes):
    return {"Callsign": "W1AAA", "Frequency": "146.94000", "Input Freq": "146.34000", "PL": "100.0", "FM Analog": "Yes",
            "Nearest City": "Town", "State": "Vermont", "Operational Status": "On-air", **changes}


def save(service, key="secret-key", **more):
    return client.put(f"/api/keys/{service}", json={"key": key, **more})


def fetch(service, body=STATES):
    if service.startswith("radioid") and not keys.get("radioid"):
        save("radioid")  # RadioID downloads need a key; test_radioid_download_needs_a_key checks that
    return client.put(f"/api/fetch/{service}", json=body)


def a_day_later():
    """Make every logged download a day older, so a once-a-day download may run again."""
    conn = repeater_db.get_connection()
    with conn:
        conn.execute("UPDATE downloads SET at = at - 86400")
    conn.close()


def test_key_is_stored_privately_and_never_returned():
    r = save("radioid")
    assert r.json() == {"radioid": "saved", "repeaterbook": "", "brandmeister": "", "dvref": "", "wpsd": ""}
    assert stat.S_IMODE(keys.SECRET_PATH.stat().st_mode) == 0o600
    database = pathlib.Path(repeater_db.get_connection.__defaults__[0]).read_bytes()
    assert b"secret-key" not in database and keys.get("radioid") == "secret-key"     # encrypted at rest
    assert "secret-key" not in r.text + client.get("/api/keys").text + client.get("/api/data").text
    assert client.delete("/api/keys/radioid").json()["radioid"] == "" and keys.get("radioid") == ""


def test_environment_wins_and_cannot_be_overwritten(monkeypatch):
    save("brandmeister", "from-page")
    monkeypatch.setenv("BM_API_KEY", "from-env")
    assert keys.find("brandmeister") == ("from-env", "environment")
    assert save("brandmeister").status_code == 409


@pytest.mark.parametrize("key", ["", "  ", "two words", "line\r\nX-Evil: 1", "x" * 5000])
def test_bad_keys_are_refused(key):
    assert save("radioid", key).status_code in (400, 422)
    assert client.get("/api/keys").json()["radioid"] == ""


def test_other_sites_cannot_change_keys_or_start_downloads(site):
    for path in ("/api/keys/radioid", "/api/fetch/radioid"):
        assert client.post(path, json={}).status_code == 405
        r = client.options(path, headers={"Origin": "https://example.org", "Access-Control-Request-Method": "PUT"})
        assert "access-control-allow-origin" not in r.headers
    assert site.seen == []


def test_radioid_download_and_search(site):
    site.answer = files(radioid(), radioid(callsign="W1OFF", status="INACTIVE"), radioid(callsign="W1BAD", color_code=None))
    save("radioid")
    assert fetch("radioid").json()["messages"] == [{"text": "Vermont: 1 repeaters saved from RadioID.", "error": False}]
    assert site.seen[0].headers["X-API-Token"] == "secret-key"
    site.seen.clear()
    found = client.post("/api/search-repeaters", json={"locations": [{"city": "", "state": "Vermont"}], "use_uploaded": True}).json()["repeaters"]
    assert [(r["callsign"], r["network"], r["talkgroup_count"], r["selected"]) for r in found] == [("W1EEE", "NEDECN", 1, True)]
    assert site.seen == []


def test_radioid_download_needs_a_key(site):
    site.answer = files(radioid())
    for service in ("radioid", "radioid_contacts"):
        r = client.put(f"/api/fetch/{service}", json=STATES)
        assert r.status_code == 400 and "your own RadioID key" in r.json()["detail"]
    assert site.seen == []


def forget_files():
    for f in radioid_files.CACHE_DIR.glob("*"):
        f.unlink()


def test_new_download_drops_repeaters_that_are_gone_but_an_empty_answer_changes_nothing(site):
    for rows in ((radioid(), radioid(callsign="W1OLD")), (radioid(),), (radioid(state="Maine"),)):
        site.answer = files(*rows)
        forget_files()
        last = fetch("radioid").json()["messages"][0]
    assert last["error"]
    assert client.get("/api/data").json()["lists"][0]["count"] == 1


@pytest.mark.parametrize("response,text", [
    (httpx.Response(429, headers={"Retry-After": "60"}), "in 60 seconds"),
    (httpx.Response(403), "refused"), (httpx.Response(200, text="<html>Checking"), "could not read"),
    (httpx.Response(302, headers={"Location": "https://evil.example/"}), "HTTP 302"),
])
def test_a_failure_stops_the_run_and_keeps_the_key_private(site, response, text):
    site.answer = lambda request: response
    save("radioid")
    r = fetch("radioid", {"states": ["Vermont", "Maine"]})
    tries = 1 + (fetchers.AUTO_RETRIES if response.status_code == 429 else 0)  # asked to wait: tried again by itself
    assert len(site.seen) == tries and text in r.json()["messages"][0]["text"] and "secret-key" not in r.text


def test_lookup_reports_a_refused_key(site):
    site.answer = lambda request: httpx.Response(401)
    r = client.post("/api/lookup-user", json={"dmr_id": 1234567})
    assert r.status_code == 502 and "refused" in r.json()["detail"]


def test_repeaterbook_needs_a_token(site):
    assert fetch("repeaterbook").status_code == 400
    assert site.seen == []


def test_repeaterbook_download(site):
    site.answer = pages(book(), book(Callsign="W1DCS", PL="D023"), book(Callsign="W1OFF", **{"Operational Status": "Off-air"}),
                        book(Callsign="W1DMR", **{"FM Analog": "No"}), book(Callsign="W1CAR", PL="CSQ"))
    save("repeaterbook", "rbuapp_x")
    assert "3 repeaters saved" in fetch("repeaterbook").json()["messages"][0]["text"]
    sent = site.seen[0]
    assert (sent.url.host, sent.url.params["state_id"]) == ("www.repeaterbook.com", "50")
    assert (sent.headers["X-RB-App-Token"], sent.headers["User-Agent"]) == ("rbuapp_x", UA)
    found = client.post("/api/search-analog", json={"locations": [{"city": "", "state": "Vermont"}]}).json()["repeaters"]
    assert {r["callsign"]: r["ctcss_encode"] for r in found} == {"W1AAA": "100.0", "W1DCS": "D023N", "W1CAR": "None"}


def test_repeaterbook_explains_a_refusal(site):
    site.answer = lambda request: httpx.Response(403, json={"error": "ua_mismatch"})
    save("repeaterbook")
    assert "User-Agent does not match" in fetch("repeaterbook").json()["messages"][0]["text"]


def test_repeaterbook_results_expire(site, monkeypatch):
    site.answer = pages(book())
    save("repeaterbook")
    fetch("repeaterbook")
    conn = repeater_db.get_connection()
    with conn:
        conn.execute("UPDATE fetched_analog SET imported_at = datetime('now', '-25 hours')")
    monkeypatch.setenv("REPEATERBOOK_KEEP_HOURS", "48")  # an old setting that must no longer work
    monkeypatch.setattr(repeater_db, "DB_PATH", repeater_db.get_connection.__defaults__[0])
    assert client.get("/api/health").json()["repeater_db"]  # the container's own check is enough
    assert conn.execute("SELECT COUNT(*) FROM fetched_analog").fetchone()[0] == 0
    conn.close()


def test_brandmeister_download_fills_the_talkgroup_list(site):
    site.answer = lambda request: httpx.Response(200, json=[{"id": 1, "callsign": "W1EEE", "tx": "441", "rx": "446"}]
                                                 if "device" in request.url.path else {"91": "World-wide", "3150": "Vermont"})
    save("brandmeister")
    assert fetch("brandmeister", {}).json()["messages"][0]["text"].startswith("2 talkgroups and 1 repeater")
    assert site.seen[0].headers["Authorization"] == "Bearer secret-key"
    client.delete("/api/keys/brandmeister")
    assert client.get("/api/hotspot-talkgroups").json()["groups"]


def test_bad_brandmeister_key_does_not_break_search(site):
    save("brandmeister")
    site.answer = lambda request: files(radioid(ipsc_network="BrandMeister"))(request) if "radioid" in request.url.host else httpx.Response(401)
    fetch("radioid")
    r = client.post("/api/search-repeaters", json={"locations": [{"city": "", "state": "Vermont"}]})
    assert r.status_code == 200 and len(r.json()["repeaters"]) == 1


def test_bad_requests(site):
    assert fetch("radioid", {"states": []}).status_code == 400
    assert fetch("radioid", {"states": ["Nowhere"]}).status_code == 400
    assert fetch("radioid", {"states": ["Vermont"] * 11}).status_code == 422
    assert fetch("other").status_code == 404 and save("other").status_code == 404
    assert site.seen == []


def test_database_from_the_previous_version_is_upgraded(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute("""CREATE TABLE uploaded_dmr (callsign TEXT NOT NULL, city TEXT NOT NULL, state TEXT NOT NULL, country TEXT,
        rx_freq REAL NOT NULL, tx_freq REAL NOT NULL, color_code INTEGER NOT NULL, talkgroups TEXT NOT NULL,
        imported_at TEXT DEFAULT (datetime('now')), PRIMARY KEY (callsign, rx_freq, tx_freq, color_code, state, city))""")
    old.execute("INSERT INTO uploaded_dmr VALUES ('W1EEE','Far','Vermont','',441,446,2,'[]','2026-01-01')")
    old.execute("CREATE TABLE repeaterbook_requests (requested_at REAL NOT NULL)")
    old.execute("INSERT INTO repeaterbook_requests VALUES (1000)")
    old.commit()
    old.close()
    for _ in range(2):
        conn = repeater_db.get_connection(path)
        assert [r.network for r in repeater_db.search_uploaded_dmr(conn, "Vermont")] == ["Not listed"]
        assert repeater_db.repeaterbook_limits(conn, "Vermont", 1001)[1:] == (1, False)
        conn.close()


@pytest.mark.parametrize("network,prefix", [("BM, DMR-MARC, M17", "BM"), ("Brandmeister/DMR-MARC/TGIF", "BM"), ("NEDECN", "NE"),
                                            ("TGIF", "DMR"), ("BrandMesiter", "BM"), ("Tristate", "DMR"), ("DMR-MARC", "DM"),
                                            ("branmister", "BM"), ("BrandNeister", "BM"), ("Brandmaster", "BM"), ("DMRMARC", "DM"),
                                            ("nedecn", "NE"), ("NECECN", "NE"), ("CT-ARES-PVRA", "CA"), ("CT ARES", "CA"),
                                            ("Bronx-Turbo", "BX"), ("BRONXTRBO", "BX"), ("NY-DMR", "NY"), ("DMR- NYNJ", "DMR"),
                                            ("cnharcNET BrandMeister", "BM"), ("DMR-MARC/BrandMeister", "DM"), ("", "DMR"),
                                            ("Not listed", "DMR"), ("Upstate NY", "DMR")])
def test_network_prefix(network, prefix):
    assert network_prefix(network) == prefix


# --- RepeaterBook request limits ---

TEN = ["Alabama", "Alaska", "Arizona", "Arkansas", "California", "Colorado", "Connecticut", "Delaware", "Florida", "Georgia"]


@pytest.fixture
def clock(monkeypatch):
    """Move time forward for the limits. Saved rows keep their real timestamps."""
    import time as real
    from codeplug import fetchers

    class Clock:
        offset = 0.0

        def time(self):
            return real.time() + self.offset
    fake = Clock()
    monkeypatch.setattr(fetchers, "time", fake)
    monkeypatch.setattr(fetchers, "_sleep", lambda seconds: setattr(fake, "offset", fake.offset + seconds))  # waits pass
    return fake


def texts(response):
    return " ".join(m["text"] for m in response.json()["messages"])


def test_daily_limit_counts_every_request_and_survives_delete(site, clock):
    site.answer = pages(book())
    save("repeaterbook")
    fetch("repeaterbook", {"states": TEN})
    assert len(site.seen) == 10
    client.delete("/api/data/repeaterbook_api")
    save("repeaterbook", "another-token")
    for states in (["Vermont", "Maine"], ["Texas"]):
        assert "limit of 10" in texts(fetch("repeaterbook", {"states": states}))
    assert len(site.seen) == 10
    clock.offset = 24 * 3600 + 5
    assert "saved" in texts(fetch("repeaterbook"))
    assert len(site.seen) == 11


def test_each_account_has_its_own_repeaterbook_limits_and_data(site, clock, monkeypatch):
    """RepeaterBook approved this app as a distributed client: each account uses its own token, gets its own 10
    requests a day and one per state, and sees only what it downloaded itself (no redistribution)."""
    site.answer = pages(book())
    save("repeaterbook", "rbuapp_owner")
    assert "1 repeaters saved" in texts(fetch("repeaterbook"))
    conn = repeater_db.get_connection()
    owner = users.owner_id(conn)
    with conn:
        alice = conn.execute("INSERT INTO users (username) VALUES ('alice')").lastrowid
    conn.close()
    monkeypatch.setattr(users, "for_request", lambda scope: alice)
    vermont = {"locations": [{"city": "", "state": "Vermont"}]}
    assert client.post("/api/search-analog", json=vermont).json()["repeaters"] == []   # the owner's are not hers
    assert "repeaterbook_api" not in {d["kind"] for d in client.get("/api/data").json()["lists"]}
    assert client.get("/api/download-ages").json()["repeaterbook"] == "Not downloaded yet."
    assert fetch("repeaterbook").status_code == 400                                      # her own token is needed
    save("repeaterbook", "rbuapp_alice")
    site.answer = pages(book(Callsign="W1ALI"))
    assert "1 repeaters saved" in texts(fetch("repeaterbook"))                          # Vermont again: her own
    assert site.seen[-1].headers["X-RB-App-Token"] == "rbuapp_alice"
    found = client.post("/api/search-analog", json=vermont).json()["repeaters"]
    assert [r["callsign"] for r in found] == ["W1ALI"]
    fetch("repeaterbook", {"states": TEN[1:]})                                           # 9 more: 10 in all
    assert "limit of 10" in texts(fetch("repeaterbook", {"states": ["Texas"]}))
    monkeypatch.setattr(users, "for_request", lambda scope: owner)
    found = client.post("/api/search-analog", json=vermont).json()["repeaters"]
    assert [r["callsign"] for r in found] == ["W1AAA"]                                  # hers replaced none of his
    assert "saved" in texts(fetch("repeaterbook", {"states": ["Maine"]}))               # his limit is his own
    conn = repeater_db.get_connection()
    users.delete(conn, alice, owner)                                                     # her data goes with her
    assert conn.execute("SELECT COUNT(*) FROM fetched_analog WHERE added_by = ?", (alice,)).fetchone()[0] == 0
    conn.close()


def test_repeaterbook_data_from_before_belongs_to_who_downloaded_it(tmp_path):
    path = tmp_path / "old.db"
    conn = repeater_db.get_connection(path)
    with conn:
        conn.execute("DELETE FROM migrations WHERE name = 'repeaterbook-data-belongs-to-its-downloader'")
        conn.execute("INSERT INTO fetched_analog (callsign, state, rx_freq, tx_freq) VALUES ('W1OLD', 'Vermont', 146.94, 146.34)")
        conn.execute("INSERT INTO repeaterbook_requests (requested_at, state) VALUES (1000, 'Vermont')")
        conn.execute("INSERT INTO downloads (at, user_id, service, state, ok) VALUES (1001, 7, 'repeaterbook', 'Vermont', 1)")
    conn.close()
    conn = repeater_db.get_connection(path)
    assert conn.execute("SELECT added_by FROM fetched_analog").fetchone()[0] == 7
    assert conn.execute("SELECT user_id FROM repeaterbook_requests").fetchone()[0] == 7
    assert repeater_db.repeaterbook_limits(conn, "Vermont", 1002, owner=7)[1:] == (1, True)
    assert repeater_db.repeaterbook_limits(conn, "Vermont", 1002, owner=8)[1:] == (0, False)
    conn.close()


def test_failed_requests_count_too(site):
    site.answer = lambda request: httpx.Response(500)
    save("repeaterbook")
    fetch("repeaterbook")
    assert "already requested" in texts(fetch("repeaterbook"))
    assert len(site.seen) == 1
    for state in TEN:
        fetch("repeaterbook", {"states": [state]})
    assert len(site.seen) == 10


def test_deleting_results_does_not_allow_a_second_request(site):
    site.answer = pages(book())
    save("repeaterbook")
    fetch("repeaterbook")
    client.delete("/api/data/repeaterbook_api")
    assert "already requested" in texts(fetch("repeaterbook"))
    assert len(site.seen) == 1


def test_repeated_state_is_skipped_and_the_others_continue(site, clock):
    site.answer = pages(book())
    save("repeaterbook")
    fetch("repeaterbook")
    r = fetch("repeaterbook", {"states": ["Vermont", "Maine"]}).json()["messages"]
    assert "already requested" in r[0]["text"] and not r[0]["error"] and "Maine: 1 repeaters saved" in r[1]["text"]
    assert [s.url.params["state_id"] for s in site.seen] == ["50", "23"]
    clock.offset = 24 * 3600 + 5
    fetch("repeaterbook")
    assert len(site.seen) == 3


@pytest.mark.parametrize("header,seconds", [({"Retry-After": "7200"}, 7200), ({}, 3600), ({"Retry-After": "soon"}, 3600)])
def test_pause_after_too_many_requests(site, clock, header, seconds):
    site.answer = lambda request: httpx.Response(429, headers=header)
    save("repeaterbook")
    assert "paused" in texts(fetch("repeaterbook", {"states": ["Vermont", "Maine"]}))
    site.answer = pages(book())
    clock.offset = seconds - 400                      # too long to wait out: reported
    assert "asked for a pause" in texts(fetch("repeaterbook"))
    assert len(site.seen) == 1
    clock.offset = seconds - 10                       # a short wait left: waited out by itself
    assert "Vermont: 1 repeaters saved" in texts(fetch("repeaterbook"))
    assert clock.offset >= seconds and len(site.seen) == 2
    assert "saved" in texts(fetch("repeaterbook", {"states": ["Maine"]}))


def test_requests_are_spaced_out(site, no_waiting):
    from codeplug.fetchers import REPEATERBOOK_SPACING
    site.answer = pages(book())
    save("repeaterbook")
    fetch("repeaterbook", {"states": ["Vermont", "Maine", "Texas"]})
    assert len(site.seen) == 3 and len(no_waiting) == 2
    assert all(0 < w <= REPEATERBOOK_SPACING for w in no_waiting) and REPEATERBOOK_SPACING >= 15


def test_a_request_refused_as_too_many_can_be_repeated_after_the_pause(site, clock):
    site.answer = lambda request: httpx.Response(429, headers={"Retry-After": "7200"})   # too long to wait for
    save("repeaterbook")
    r = texts(fetch("repeaterbook", {"states": ["Vermont", "Maine"]}))
    assert "paused" in r and "Vermont can be requested again" in r
    site.answer = pages(book())
    clock.offset = 7210
    assert "Vermont: 1 repeaters saved" in texts(fetch("repeaterbook"))
    assert "already requested" in texts(fetch("repeaterbook"))      # the one that answered still counts
    assert len(site.seen) == 2


def test_a_short_pause_is_waited_out_and_the_run_continues(site, clock):
    answers = iter([httpx.Response(429, headers={"Retry-After": "60"})])
    site.answer = lambda request: next(answers, None) or pages(book())(request)
    save("repeaterbook")
    started = clock.offset
    r = fetch("repeaterbook", {"states": ["Vermont", "Maine"]}).json()["messages"]
    assert ["Vermont: 1 repeaters saved" in r[0]["text"], "Maine: 1 repeaters saved" in r[1]["text"]] == [True, True]
    assert len(site.seen) == 3 and clock.offset - started >= 60   # refused, tried again after the pause, then Maine


def test_progress_is_reported(site):
    seen = []
    site.answer = pages(book())
    save("repeaterbook")
    fetchers.fetch_states("repeaterbook", ["Vermont", "Maine"], lambda *a: seen.append(a[:3]))
    assert seen[0] == (0, 2, "Vermont (1 of 2)") and (1, 2, "Maine (2 of 2)") in seen and seen[-1] == (2, 2, "Done")
    r = client.get("/api/fetch-progress").json()
    assert r["running"] is False and r["wait"] == 0 and "wait_until" not in r


def test_retry_after_can_be_a_date():
    from codeplug.fetchers import _retry_after
    assert _retry_after("Thu, 01 Jan 1970 02:00:00 GMT", 0) == 7200


# --- RadioID files ---

def test_file_is_downloaded_once_a_day_then_deleted(site):
    import os
    import time
    site.answer = files(radioid(), radioid(state="Maine"))
    for states in (["Vermont"], ["Maine"], ["Vermont", "Maine"]):
        assert not any(m["error"] for m in fetch("radioid", {"states": states}).json()["messages"])
    # each file once, a missing one (404) too
    assert [str(r.url) for r in site.seen] == ["https://radioid.net/static/" + n for n in
                                               ("rptrs.json", *radioid_files.OTHER_REPEATERS.values())]
    path = radioid_files.CACHE_DIR / "rptrs.json"
    for p in radioid_files.CACHE_DIR.glob("*"):
        os.utime(p, (time.time() - 24 * 3600 - 5,) * 2)
    client.get("/api/health")
    assert not path.exists() and len(site.seen) == 4
    fetch("radioid")
    assert len(site.seen) == 8


def test_broken_download_is_not_kept(site):
    for bad in (httpx.Response(200, text="<html>"), httpx.Response(200, json=[]), httpx.Response(200, json={"rptrs": [1]})):
        site.answer = lambda request: bad
        assert fetch("radioid").json()["messages"][0]["error"]
        assert not list(radioid_files.CACHE_DIR.glob("*"))


def test_talkgroups_come_from_the_notes_when_none_are_listed(site):
    site.answer = files(radioid(talkgroups=[], map_info="Time Slot #1 - Group Call 3 = North America<br>Time Slot #2 - Group Call 9"))
    fetch("radioid")
    found = client.post("/api/search-repeaters", json={"locations": [{"city": "", "state": "Vermont"}]}).json()["repeaters"]
    assert found[0]["timeslot_summary"] == "TS1:3, TS2:9"


def test_own_id_is_looked_up_once(site):
    site.answer = files()
    for _ in range(2):
        r = client.post("/api/lookup-user", json={"dmr_id": 1234567}).json()
        assert (r["callsign"], r["name"], r["state"]) == ("W1ZZZ", "José Long, Name Of Someone", "Vermont")
        assert r["nxdn_id"] == 12345
        forget_files()
    assert [r.url.path for r in site.seen] == ["/static/user.csv", "/static/nxdn.csv"]  # each once
    assert client.post("/api/lookup-user", json={"dmr_id": 999}).status_code == 404


def test_contact_list(site):
    import csv
    import io
    import zipfile
    site.answer = files()
    assert texts(fetch("radioid_contacts", {"states": ["Vermont", "Maine"]})) == (
        "Vermont: 1 contacts saved from RadioID. Maine: 1 contacts saved from RadioID.")
    body = {"locations": [{"city": "", "state": "Vermont"}], "dmr_id": 1234567, "callsign": "W1ZZZ", "city": "", "state": "Vermont",
            "networks": [], "selected_repeaters": [], "hotspot_tg_ids": [91], "initials": "ZZ"}
    for wanted in (False, True):
        z = zipfile.ZipFile(io.BytesIO(client.post("/api/generate", json={**body, "include_contacts": wanted}).content))
        assert ("digital_contacts.csv" in z.namelist()) == wanted == ("RadioID.net: https" in z.read("README.txt").decode())
    rows = list(csv.reader(io.StringIO(z.read("digital_contacts.csv").decode())))
    assert rows == [["No.", "ID", "Repeater", "Name", "City", "Province", "Country", "Remark", "Type", "Alert Call"],
                    ["1", "1234567", "W1ZZZ", "Jose Long Name O", "Town", "Vermont", "United States", "", "Private Call", "0"]]


@pytest.mark.parametrize("network,groups", [
    ("BM, DMR-MARC, M17", {"BrandMeister", "DMR-MARC"}), ("BrandMesiter", {"BrandMeister"}), ("NEDECN", {"Other"}), ("", {"Other"}),
    ("Not listed", {"Other"}), ("TriStateDMR", {"Tristate"}), ("Chicagoland C-Bridge", {"ChicagoLand-CC"}), ("MARC", {"DMR-MARC"})])
def test_network_choices(site, network, groups):
    site.answer = files(radioid(ipsc_network=network))
    fetch("radioid")
    for choice in ("BrandMeister", "DMR-MARC", "Tristate", "ChicagoLand-CC", "Other"):
        r = client.post("/api/search-repeaters", json={"locations": [{"city": "", "state": "Vermont"}], "networks": [choice]}).json()
        assert bool(r["repeaters"]) == (choice in groups) and r["missing_states"] == []


# --- RepeaterBook credit ---

def test_repeaterbook_data_is_credited_in_results_and_codeplug(site):
    import io
    import zipfile
    site.answer = pages(book())
    save("repeaterbook")
    fetch("repeaterbook")
    me = users.user_id()
    conn = repeater_db.get_connection()
    for source, call, rx in (("upload:repeaterbook", "W1UPL", 147.0), ("pdf:x", "W1PDF", 147.3)):
        repeater_db.insert_repeater(conn, source=source, callsign=call, city=call, state="Vermont", rx_freq=rx, tx_freq=rx + .6)
    conn.execute("UPDATE repeaters SET added_by = ? WHERE callsign = 'W1UPL'", (me,))  # the owner's upload
    conn.commit()
    conn.close()
    where = [{"city": "", "state": "Vermont"}]
    found = client.post("/api/search-analog", json={"locations": where}).json()["repeaters"]
    assert {r["callsign"]: r["from_repeaterbook"] for r in found} == {"W1AAA": True, "W1UPL": True, "W1PDF": False}

    for chosen in found:
        r = client.post("/api/generate", json={
            "locations": where, "dmr_id": 1234567, "callsign": "W1ZZZ", "city": "", "state": "Vermont", "networks": [],
            "use_uploaded": True, "selected_repeaters": [], "hotspot_tg_ids": [], "initials": "ZZ", "selected_analog": [chosen]})
        assert r.status_code == 200, r.text
        readme = zipfile.ZipFile(io.BytesIO(r.content)).read("README.txt").decode()
        assert "Data courtesy of RepeaterBook.com" in readme  # every README credits every source


# --- BrandMeister without a key ---

def brandmeister_site(request):
    path = request.url.path
    if "radioid" in request.url.host:
        return files(radioid(talkgroups=[], ipsc_network="BrandMeister"))(request)
    if path.endswith("/device/"):
        return httpx.Response(200, json=[{"id": 7, "callsign": "W1EEE", "tx": "441", "rx": "446"}])
    if "/device/7/" in path:
        return httpx.Response(200, json=[{"talkgroup": "3150", "slot": "2"}])
    return httpx.Response(200, json={"91": "World-wide", "3150": "Vermont"})


def test_brandmeister_works_without_a_key_after_the_user_asks(site):
    import csv
    import io
    import zipfile
    site.answer = brandmeister_site
    fetch("radioid")
    body = {"locations": [{"city": "", "state": "Vermont"}]}

    # Nothing goes to BrandMeister on its own.
    assert not client.get("/api/hotspot-talkgroups").json()["groups"]
    assert client.post("/api/search-repeaters", json=body).json()["repeaters"][0]["bm_verified"] is False
    assert not [r for r in site.seen if "brandmeister" in r.url.host]

    assert "2 talkgroups and 1 repeater" in texts(fetch("brandmeister", {}))
    assert client.get("/api/hotspot-talkgroups").json()["groups"]
    found = client.post("/api/search-repeaters", json=body).json()["repeaters"][0]
    assert found["bm_verified"] is True
    r = client.post("/api/generate", json={
        **body, "dmr_id": 1234567, "callsign": "W1ZZZ", "city": "", "state": "Vermont", "networks": ["BrandMeister"],
        "selected_repeaters": [found["key"]], "hotspot_tg_ids": [], "initials": "ZZ"})
    groups = zipfile.ZipFile(io.BytesIO(r.content)).read("talk_groups.csv").decode()
    assert {g["ID"] for g in csv.DictReader(io.StringIO(groups))} >= {"3150"}
    sent = [r for r in site.seen if "brandmeister" in r.url.host]
    assert len(sent) == 3 and not any("Authorization" in r.headers for r in sent)


def test_failed_brandmeister_refresh_keeps_the_saved_list(site):
    site.answer = brandmeister_site
    fetch("brandmeister", {})
    a_day_later()
    site.answer = lambda request: httpx.Response(503)
    assert "HTTP 503" in texts(fetch("brandmeister", {}))
    assert client.get("/api/hotspot-talkgroups").json()["groups"]


def test_only_the_approved_user_agent_is_sent(site, monkeypatch):
    import json
    site.answer = pages(book())
    keys.KEYS_PATH.parent.mkdir(parents=True, exist_ok=True)
    keys.KEYS_PATH.write_text(json.dumps({"repeaterbook_user_agent": "Old/1.0"}))  # saved by an earlier version
    monkeypatch.setenv("REPEATERBOOK_USER_AGENT", "Other/1.0")
    save("repeaterbook")
    fetch("repeaterbook")
    assert site.seen[0].headers["User-Agent"] == UA
    assert json.loads(keys.KEYS_PATH.read_text()) == {"repeaterbook_user_agent": "Old/1.0"}   # left as it was


# --- Accounts ---

def test_a_single_user_install_moves_into_the_owner_account(site):
    import json
    from codeplug import users
    keys.KEYS_PATH.parent.mkdir(parents=True, exist_ok=True)
    keys.KEYS_PATH.write_text(json.dumps({"radioid": "old-radioid", "repeaterbook": "rbuapp_old", "bad": "x"}))
    conn = repeater_db.get_connection()
    with conn:
        conn.execute("INSERT INTO settings VALUES ('dmr_id', '3100001'), ('states', '[\"Vermont\"]')")
    conn.close()
    assert client.get("/api/settings").json()["dmr_id"] == 3100001
    assert client.get("/api/keys").json() == {"radioid": "saved", "repeaterbook": "saved", "brandmeister": "", "dvref": "", "wpsd": ""}
    assert keys.get("repeaterbook") == "rbuapp_old"
    assert client.get("/api/me").json() == {"id": 1, "username": "owner", "is_admin": True, "auth": "none",
                                            "has_password": False, "linked": False, "password_sign_in": False}
    client.delete("/api/keys/radioid")
    assert keys.get("radioid") == "" and keys.KEYS_PATH.exists()       # moved once; the file is left alone
    conn = repeater_db.get_connection()
    assert [r[0] for r in conn.execute("SELECT username FROM users")] == ["owner"]
    conn.close()


def test_settings_and_keys_belong_to_one_account(site, monkeypatch):
    from codeplug import users
    conn = repeater_db.get_connection()
    owner = users.owner_id(conn)
    with conn:
        other = conn.execute("INSERT INTO users (username) VALUES ('second')").lastrowid
    conn.close()
    save("repeaterbook", "rbuapp_owner")
    client.put("/api/settings", json={"dmr_id": 3100001})
    monkeypatch.setattr(users, "for_request", lambda scope: other)       # the next requests are the second account's
    assert client.get("/api/keys").json()["repeaterbook"] == ""
    assert client.get("/api/settings").json()["dmr_id"] is None
    save("repeaterbook", "rbuapp_second")
    client.put("/api/settings", json={"dmr_id": 3100002})
    site.answer = pages(book())
    fetch("repeaterbook")
    assert site.seen[0].headers["X-RB-App-Token"] == "rbuapp_second"    # the download uses the asker's own key
    monkeypatch.setattr(users, "for_request", lambda scope: owner)
    assert client.get("/api/settings").json()["dmr_id"] == 3100001
    assert keys.get("repeaterbook") == "rbuapp_owner"


def test_other_sign_in_modes_are_refused_until_they_exist(monkeypatch):
    from codeplug import users
    monkeypatch.setenv("CODEPLUGGER_AUTH", "proxy")
    with pytest.raises(RuntimeError):
        users.mode()


def test_brandmeister_downloads_once_a_day_for_everyone_and_notes_who_asked(site, monkeypatch):
    from codeplug import users
    site.answer = brandmeister_site
    assert "2 talkgroups" in texts(fetch("brandmeister", {}))
    conn = repeater_db.get_connection()
    users.owner_id(conn)
    with conn:
        other = conn.execute("INSERT INTO users (username) VALUES ('second')").lastrowid
    conn.close()
    monkeypatch.setattr(users, "for_request", lambda scope: other)
    site.seen.clear()
    assert "less than a day ago by owner" in texts(fetch("brandmeister", {}))
    assert site.seen == []
    a_day_later()
    assert "2 talkgroups" in texts(fetch("brandmeister", {}))


def test_lists_name_who_asked_for_a_download(site, monkeypatch):
    from codeplug import users
    conn = repeater_db.get_connection()
    users.owner_id(conn)
    with conn:
        other = conn.execute("INSERT INTO users (username) VALUES ('second')").lastrowid
    conn.close()
    monkeypatch.setattr(users, "for_request", lambda scope: other)
    site.answer = files(radioid())
    fetch("radioid")
    row = client.get("/api/data").json()["lists"][0]["per_state"][0]
    assert (row["state"], row["by"], row["added_by"], row["can_delete"]) == ("Vermont", "second", None, False)


# ---------------------------------------------------------------------------
# Contacts by continent
# ---------------------------------------------------------------------------

WORLD = ("RADIO_ID,CALLSIGN,FIRST_NAME,LAST_NAME,CITY,STATE,COUNTRY\n"
         "1234567,W1ZZZ,Al,Zed,Town,Vermont,United States\n"
         "1234568,W1YYY,Bo,,Lake,Maine,United States\n"
         "3020001,VE1AAA,Cy,,Halifax,Nova Scotia,Canada\n"
         "2620001,DL1AAA,Di,,Berlin,Berlin,Germany\n"
         "2350001,G4AAA,Ed,,York,England,United Kingdom\n"
         "5050001,VK2AAA,Flo,,Sydney,NSW,Australia\n"
         "9990001,X1AAA,Gus,,Nowhere,,Atlantis\n"
         "9990002,X1BBB,Hal,,Nowhere,,Atlantis\n")


def test_country_names_match_loosely():
    from codeplug.continents import CONTINENTS, continent_of
    assert continent_of("United States") == continent_of("UNITED STATES ") == "North America"
    assert continent_of("The Bahamas") == continent_of("Bahamas") == "North America"
    assert continent_of("Curaçao") == "North America"
    assert continent_of("Korea, Republic of") == continent_of("South Korea") == "Asia"
    assert continent_of("Germany") == "Europe" and continent_of("Brazil") == "South America"
    assert continent_of("Atlantis") == "" and continent_of("") == ""
    # RadioID's own spellings, seen in its user list on 2026-12-24
    assert [continent_of(n) for n in ("Argentina Republic", "Bosnia and Hercegovina", "Luxemburg", "U.S. Virgin Islands",
                                      "Aaland Islands", "Swasiland", "Mauretania", "Ascension Island")] == \
        ["South America", "Europe", "Europe", "North America", "Europe", "Africa", "Africa", "Africa"]
    assert len(CONTINENTS) == 6


def test_contacts_by_continent(site):
    site.answer = files(people=WORLD)
    r = fetch("radioid_contacts", {"continents": ["North America", "Europe"]})
    assert r.status_code == 200, r.text
    assert texts(r) == ("North America: 3 people saved from RadioID. Europe: 2 people saved from RadioID. "
                        "2 people live in countries this app does not place on a continent yet, so no continent "
                        "download has them: Atlantis (2).")
    assert [q.url.path for q in site.seen] == ["/static/user.csv"]  # one file for everything
    data = client.get("/api/data").json()
    lists = {s["state"]: s["count"] for l in data["lists"] if l["kind"] == "radioid_contacts" for s in l["per_state"]}
    assert lists == {"North America": 3, "Europe": 2}
    assert data["contacts_by_continent"] == {"North America": 3, "South America": 0, "Europe": 2, "Asia": 0,
                                             "Africa": 0, "Oceania": 0}
    # A state download later takes its people into the state's own list, and back again
    assert texts(fetch("radioid_contacts", {"states": ["Vermont"]})) == "Vermont: 1 contacts saved from RadioID."
    data = client.get("/api/data").json()
    lists = {s["state"]: s["count"] for l in data["lists"] if l["kind"] == "radioid_contacts" for s in l["per_state"]}
    assert lists == {"North America": 2, "Europe": 2, "Vermont": 1}
    assert data["contacts_by_continent"]["North America"] == 3
    # An admin deletes a continent's list
    assert client.delete("/api/data/radioid_contacts", params={"state": "Europe", "by": "site"}).json() == {"removed": 2}
    assert client.get("/api/data").json()["contacts_by_continent"]["Europe"] == 0


def test_continent_requests_are_checked(site):
    assert fetch("radioid_contacts", {"continents": ["Atlantis"]}).status_code == 400
    assert fetch("radioid", {"continents": ["Europe"]}).status_code == 400
    assert fetch("radioid_contacts", {"continents": []}).json()["detail"].startswith("Add at least one state")
    keys.save({"radioid": ""})
    r = client.put("/api/fetch/radioid_contacts", json={"continents": ["Europe"]})
    assert r.status_code == 400 and "your own RadioID key" in r.json()["detail"]
    assert site.seen == []


def contacts_zip(body):
    import zipfile
    resp = client.post("/api/generate", json=body)
    assert resp.status_code == 200, resp.text
    return zipfile.ZipFile(io.BytesIO(resp.content))


GEN = {"locations": [{"city": "", "state": "Vermont"}], "dmr_id": 1234567, "callsign": "W1ZZZ", "city": "",
       "state": "Vermont", "networks": [], "selected_repeaters": [], "hotspot_tg_ids": [91], "initials": "ZZ"}


def test_codeplug_takes_contacts_by_continent(site):
    site.answer = files(people=WORLD)
    fetch("radioid_contacts", {"continents": ["North America", "Europe", "Oceania"]})
    z = contacts_zip({**GEN, "contact_continents": ["Europe"]})
    ids = [r["ID"] for r in csv.DictReader(io.StringIO(z.read("digital_contacts.csv").decode()))]
    assert sorted(ids) == ["2350001", "2620001"]
    z = contacts_zip({**GEN, "include_contacts": True, "contact_continents": ["Oceania"]})
    ids = [r["ID"] for r in csv.DictReader(io.StringIO(z.read("digital_contacts.csv").decode()))]
    assert ids == ["1234567", "5050001"]  # Vermont, from the North America list, and Australia
    assert client.post("/api/generate", json={**GEN, "contact_continents": ["Atlantis"]}).status_code == 400


def test_more_contacts_than_the_radio_holds(site, monkeypatch):
    from codeplug import csv_export
    site.answer = files(people=WORLD)
    fetch("radioid_contacts", {"continents": ["North America", "Europe", "Oceania"]})
    monkeypatch.setattr(csv_export, "FACTORY_CONTACTS", 3)
    monkeypatch.setattr(csv_export, "WAVEX_CONTACTS", 4)
    z = contacts_zip({**GEN, "contact_continents": ["North America", "Europe", "Oceania"]})
    ids = [r["ID"] for r in csv.DictReader(io.StringIO(z.read("digital_contacts.csv").decode()))]
    assert ids == ["1234567", "1234568", "3020001"]  # Vermont, then the United States, then North America
    assert "3 more people were chosen, but the radio holds 3" in z.read("README.txt").decode()
    z = contacts_zip({**GEN, "contact_continents": ["North America", "Europe", "Oceania"], "firmware": "wavex",
                      "wavex_project": {"format": "wavex-dm32-channel-manager", "version": 1,
                                        "identity": {"call": "KQ9I", "dmrId": 3179879}}})
    rows = list(csv.DictReader(io.StringIO(z.read("wavex_dmr_ids.csv").decode())))
    assert [r["Radio ID"] for r in rows][:2] == ["1234567", "1234568"] and len(rows) == 4
    assert "2 more people were chosen, but the radio holds 4" in z.read("README.txt").decode()


def test_old_contacts_get_their_state_as_area(tmp_path):
    db = tmp_path / "old.db"
    old = sqlite3.connect(db)
    old.execute("CREATE TABLE contacts (radio_id INTEGER PRIMARY KEY, callsign TEXT NOT NULL, name TEXT, city TEXT, "
                "state TEXT, country TEXT, imported_at TEXT DEFAULT (datetime('now')))")
    old.execute("INSERT INTO contacts (radio_id, callsign, state, country) VALUES (1, 'W1A', 'Vermont', 'United States')")
    old.commit()
    old.close()
    conn = repeater_db.get_connection(db)
    assert conn.execute("SELECT area FROM contacts").fetchone()[0] == "Vermont"
    assert [s["state"] for l in repeater_db.list_uploads(conn) for s in l["per_state"]] == ["Vermont"]
    conn.close()


def test_lookup_by_callsign_or_nxdn_id_fills_in_the_rest(site):
    site.answer = files()
    r = client.post("/api/lookup-user", json={"callsign": " w1zzz "}).json()
    assert (r["dmr_id"], r["nxdn_id"], r["callsign"], r["dmr_ids"], r["nxdn_ids"]) == (1234567, 12345, "W1ZZZ", [1234567], [12345])
    forget_files()
    r = client.post("/api/lookup-user", json={"nxdn_id": 12345}).json()
    assert (r["dmr_id"], r["nxdn_id"], r["callsign"]) == (1234567, 12345, "W1ZZZ")
    # given together, a DMR ID and NXDN ID are taken as they are: nothing is downloaded
    forget_files()
    seen = len(site.seen)
    r = client.post("/api/lookup-user", json={"dmr_id": 1234567, "nxdn_id": 222}).json()
    assert (r["dmr_id"], r["nxdn_id"]) == (1234567, 222) and len(site.seen) == seen
    assert client.post("/api/lookup-user", json={"callsign": "K0NONE"}).status_code == 404
    assert client.post("/api/lookup-user", json={"nxdn_id": 54321}).status_code == 404
    assert client.post("/api/lookup-user", json={}).status_code == 400
    assert client.post("/api/lookup-user", json={"callsign": "W1 ZZZ"}).status_code == 422


def test_a_callsign_with_several_dmr_ids_lists_them(site):
    people = PEOPLE + "1234999,W1ZZZ,Second,Radio,Town,Vermont,United States\r\n"
    site.answer = files(people=people)
    r = client.post("/api/lookup-user", json={"callsign": "W1ZZZ"}).json()
    assert r["dmr_ids"] == [1234567, 1234999] and r["dmr_id"] == 1234567


def test_repeaterbook_download_asks_for_every_mode_and_keeps_the_digital_ones(site):
    site.answer = pages(
        book(),
        book(Callsign="W1DMR", Frequency="442.05000", **{"Input Freq": "447.05000", "FM Analog": "No", "DMR": "Yes",
                                                         "DMR Color Code": "3", "DMR ID": "310999"}),
        book(Callsign="W1P25", Frequency="443.10000", **{"Input Freq": "448.10000", "FM Analog": "No", "APCO P-25": "Yes",
                                                         "P-25 NAC": "293"}),
        book(Callsign="W1YSF", **{"System Fusion": "Yes", "YSF DG ID Uplink": "10"}),   # FM and YSF
        book(Callsign="W1OFFD", **{"FM Analog": "No", "DMR": "Yes", "DMR Color Code": "1",
                                   "Operational Status": "Off-air"}))
    save("repeaterbook", "rbuapp_x")
    assert "5 repeaters saved" in fetch("repeaterbook").json()["messages"][0]["text"]  # 2 analog, 3 digital
    assert "mode" not in site.seen[0].url.params                                       # every mode, one request
    conn = repeater_db.get_connection()
    try:
        digital = repeater_db.fetched_digital_in(conn, "Vermont")
        fields = json.loads(conn.execute("SELECT fields FROM site_fields WHERE site = 'repeaterbook'").fetchone()[0])
        assert {(d["callsign"], d["mode"]) for d in digital} == {("W1DMR", "DMR"), ("W1P25", "P25"), ("W1YSF", "YSF")}
        assert next(d for d in digital if d["mode"] == "DMR")["settings"] == {"color_code": 3, "dmr_id": "310999"}
        assert next(d for d in digital if d["mode"] == "P25")["settings"] == {"nac": "293"}
        assert "DMR Color Code" in fields and "Callsign" in fields and "W1DMR" not in json.dumps(fields)  # names only
        with conn:
            conn.execute("UPDATE fetched_digital SET imported_at = datetime('now', '-25 hours')")
    finally:
        conn.close()
    conn = repeater_db.get_connection()          # deleted after 24 hours, like the analog ones
    assert repeater_db.fetched_digital_in(conn, "Vermont") == []
    conn.close()


def test_repeaterbook_comes_first_for_dmr_repeaters_and_radioid_fills_in():
    from codeplug.models import Repeater, Talkgroup
    from web.app import _with_repeaterbook
    radioid = [Repeater("W1AAA", "Oldtown", "Vermont", "United States", 442.0500, 5.0, 1, "BrandMeister", "on-air",
                        [Talkgroup(3150, 1, "Vermont")]),
               Repeater("W1ZZZ", "Town", "Vermont", "United States", 444.0, 5.0, 2, "DMR-MARC", "on-air")]
    book_rows = [{"callsign": "W1AAA", "city": "Newtown", "state": "Vermont", "country": "United States",
                  "rx_freq": 442.0502, "tx_freq": 447.0502, "settings": {"color_code": 7}, "lat": 44.1, "lon": -72.5},
                 {"callsign": "W1NEW", "city": "Elsewhere", "state": "Vermont", "country": "United States",
                  "rx_freq": 145.33, "tx_freq": 144.73, "settings": {"color_code": 1}, "lat": None, "lon": None},
                 {"callsign": "W1NOCC", "city": "X", "state": "Vermont", "country": "United States",
                  "rx_freq": 441.0, "tx_freq": 446.0, "settings": {"color_code": None}, "lat": None, "lon": None}]
    out = {r.callsign: r for r in _with_repeaterbook(radioid, book_rows)}
    a = out["W1AAA"]   # RepeaterBook's frequencies, color code and town; RadioID's network and talkgroups
    assert (a.rx_freq, a.offset, a.color_code, a.city, a.lat) == (442.0502, 5.0, 7, "Newtown", 44.1)
    assert (a.network, [t.id for t in a.talkgroups], a.listed_by) == ("BrandMeister", [3150], "RepeaterBook + RadioID")
    assert out["W1ZZZ"].listed_by == "" and out["W1ZZZ"].color_code == 2          # only RadioID: as it was
    n = out["W1NEW"]
    assert (n.network, n.talkgroups, n.listed_by, n.offset) == ("Not listed", [], "RepeaterBook", -0.6)
    assert "W1NOCC" not in out                                                    # no color code: can't be used
    assert _with_repeaterbook(radioid[:1], []) == radioid[:1]                     # RepeaterBook deleted: RadioID alone


def test_radioid_repeaters_bring_its_p25_nxdn_and_dstar_lists(site):
    site.answer = files(radioid(), other={
        "p25_repeaters.json": [{"identity_type": "P25", "callsign": "W1P", "city": "Burlington, VT", "state": "Vermont",
                                "country": "United States", "frequency": "443.10000", "offset": "+5.000", "nac": "293",
                                "talkgroups": [{"talkgroup": 10200, "description": "Local"}]}],
        "nxdn_repeaters.json": [{"identity_type": "NXDN", "callsign": "W1N", "city": "Barre", "state": "Vermont",
                                 "country": "United States", "frequency": "442.30000", "offset": "+5.000", "ran": "7",
                                 "status": "ACTIVE"},
                                {"callsign": "W1GONE", "city": "Barre", "state": "Vermont", "country": "United States",
                                 "frequency": "442.40000", "offset": "+5.000", "status": "INACTIVE"}],
        # as RadioID's D-STAR list really is: "USA", "VT", the module in the callsign, "LISTED"
        "dstar_repeaters.json": [{"type": "D-STAR", "callsign": "W1D C", "system_callsign": "W1D", "module": "C",
                                  "city": "Stowe", "state": "VT", "country": "USA", "frequency": "145.13",
                                  "offset": "-0.6", "band": "2m", "status": "LISTED"},
                                 {"callsign": "W1DE B", "system_callsign": "W1DE", "module": "B", "city": "Bonn",
                                  "state": "", "country": "Germany", "frequency": "439.5", "offset": "-7.6"}]})
    assert fetch("radioid").json()["messages"][0]["text"] == "Vermont: 4 repeaters saved from RadioID."   # 1 DMR, 3 more
    conn = repeater_db.get_connection()
    try:   # RepeaterBook lists the NXDN one too, without its RAN
        repeater_db.replace_state(conn, "repeaterbook_api", "Vermont", [
            {"callsign": "W1N", "city": "Barre", "state": "Vermont", "country": "US", "rx_freq": 442.3, "tx_freq": 447.3,
             "mode": "NXDN", "settings": {"ran": ""}, "details": {"use": "OPEN"}}])
    finally:
        conn.close()
    got = {r["callsign"]: r for r in client.post("/api/search-digital",
                                                   json={"locations": [{"city": "", "state": "Vermont"}]}).json()["repeaters"]}
    assert set(got) == {"W1P", "W1N", "W1D"}
    assert (got["W1P"]["settings"], got["W1P"]["listed_by"], got["W1P"]["tx_freq"]) == \
        ({"nac": "293", "tg": "10200"}, ["RadioID"], 448.1)
    assert (got["W1N"]["settings"]["ran"], got["W1N"]["listed_by"], got["W1N"]["details"]["use"]) == \
        ("7", ["RepeaterBook", "RadioID"], "OPEN")
    assert (got["W1D"]["settings"], got["W1D"]["tx_freq"]) == ({"module": "C"}, 144.53)


def test_one_callsign_at_two_sites_on_one_frequency_is_kept_twice(site):
    # RadioID lists KB1KVD on 146.49 in two towns; RepeaterBook lists the Rehoboth one, without its RAN
    nxdn = lambda city, ran: {"callsign": "KB1KVD", "city": city, "state": "Vermont", "country": "United States",
                              "frequency": "146.49000", "offset": "-1.5", "ran": ran, "status": "ACTIVE"}
    # ... and Newton twice, under two IDs, as RadioID really does: shown once
    site.answer = files(radioid(), other={"nxdn_repeaters.json": [nxdn("Rehoboth", 2), nxdn("Newton", 1), nxdn("Newton", 1)]})
    fetch("radioid")
    conn = repeater_db.get_connection()
    try:
        repeater_db.replace_state(conn, "repeaterbook_api", "Vermont", [
            {"callsign": "KB1KVD", "city": "Rehoboth", "state": "Vermont", "country": "US", "rx_freq": 146.49,
             "tx_freq": 144.99, "mode": "NXDN", "settings": {}},
            {"callsign": "W1TWO", "city": "Aton", "state": "Vermont", "country": "US", "rx_freq": 146.94,
             "tx_freq": 146.34, "ctcss_encode": "100.0"},
            {"callsign": "W1TWO", "city": "Bton", "state": "Vermont", "country": "US", "rx_freq": 146.94,
             "tx_freq": 146.34, "ctcss_encode": "100.0"}])
    finally:
        conn.close()
    where = {"locations": [{"city": "", "state": "Vermont"}]}
    got = [(r["city"], r["settings"].get("ran"), r["listed_by"]) for r in client.post("/api/search-digital", json=where).json()["repeaters"]]
    assert sorted(got) == [("Newton", "1", ["RadioID"]), ("Rehoboth", "2", ["RepeaterBook", "RadioID"])]
    keys = [r["key"] for r in client.post("/api/search-digital", json=where).json()["repeaters"]]
    assert len(set(keys)) == 2
    analog = [r["county_name"] for r in client.post("/api/search-analog", json=where).json()["repeaters"] if r["callsign"] == "W1TWO"]
    assert sorted(analog) == ["Aton", "Bton"]


def test_an_unchanged_radioid_file_is_not_downloaded_again(site):
    """After a day the file is gone, but RadioID is asked with its ETag: a 304 keeps what is saved."""
    import os
    import time
    plain = files(radioid())

    def answer(request):
        if request.headers.get("If-None-Match") == '"v1"':
            return httpx.Response(304)
        response = plain(request)
        if response.status_code == 200:
            response.headers["ETag"] = '"v1"'
        return response
    site.answer = answer
    assert not fetch("radioid").json()["messages"][0]["error"]
    assert len(site.seen) == 4 and not any("If-None-Match" in r.headers for r in site.seen)
    for p in radioid_files.CACHE_DIR.glob("*"):
        os.utime(p, (time.time() - 24 * 3600 - 5,) * 2)
    client.get("/api/health")  # the day-old files are deleted
    message = fetch("radioid").json()["messages"][0]
    assert not message["error"] and "hasn't changed since" in message["text"] and "kept" in message["text"]
    # rptrs.json with its ETag; the lists RadioID doesn't offer are asked again after a day, and are still missing
    assert [r.headers.get("If-None-Match") for r in site.seen[4:]] == ['"v1"', None, None, None]
    assert not list(radioid_files.CACHE_DIR.glob("*.json"))  # nothing was downloaded
    assert client.get("/api/data").json()["lists"][0]["count"] == 1
    fetch("radioid")  # asked again within a day: RadioID already said it is unchanged
    assert len(site.seen) == 8
    saved = json.loads(radioid_files.VERSIONS.read_text())
    assert saved["rptrs.json"]["etag"] == '"v1"' and keys.get("radioid") not in radioid_files.VERSIONS.read_text()


def test_a_changed_radioid_file_is_downloaded_and_a_deleted_list_is_asked_in_full(site):
    import os
    import time
    version = {"tag": '"v1"'}

    def answer(request):
        if request.headers.get("If-None-Match") == version["tag"]:
            return httpx.Response(304)
        response = files(radioid(), radioid(callsign="W1NEW"))(request) if version["tag"] == '"v2"' else \
            files(radioid())(request)
        response.headers["ETag"] = version["tag"]
        return response
    site.answer = answer
    fetch("radioid")
    version["tag"] = '"v2"'
    for p in radioid_files.CACHE_DIR.glob("*"):
        os.utime(p, (time.time() - 24 * 3600 - 5,) * 2)
    client.get("/api/health")
    message = fetch("radioid").json()["messages"][0]
    assert message["text"] == "Vermont: 2 repeaters saved from RadioID."
    # a list deleted by hand has nothing to keep, so it is downloaded in full
    client.delete("/api/data/radioid?state=Vermont")
    for p in radioid_files.CACHE_DIR.glob("*"):
        p.unlink()
    before = len(site.seen)
    assert fetch("radioid").json()["messages"][0]["text"] == "Vermont: 2 repeaters saved from RadioID."
    assert not any("If-None-Match" in r.headers for r in site.seen[before:])


def test_download_ages_say_how_old_each_list_is(site):
    import time
    now = time.time()
    conn = repeater_db.get_connection()
    for at, service, state, ok in ((now - 3 * 3600, "repeaterbook", "Vermont", 1),
                                   (now - 25 * 3600, "repeaterbook", "Maine", 1),
                                   (now - 2 * 3600, "brandmeister", "", 1),
                                   (now - 600, "dvref", "", 0)):
        repeater_db.log_download(conn, users.user_id(), service, state, bool(ok), now=at)
    repeater_db.log_download(conn, 999, "repeaterbook", "Ohio", True, now=now - 60)  # someone else's: not counted
    conn.close()
    ages = client.get("/api/download-ages").json()
    assert set(ages) >= {"radioid", "radioid_contacts", "repeaterbook", "nedecn", "brandmeister", "dvref", "tgif",
                         "freestar"}
    assert ages["radioid"] == "Not downloaded yet."
    assert ages["repeaterbook"].startswith("Downloaded for 2 states: newest 3 h ago, oldest 25 h ago (Maine).")
    assert "Deleted after 24 hours for Maine: download again to use them." in ages["repeaterbook"]
    assert "Kept 24 hours: the next is deleted in 21 h." in ages["repeaterbook"]
    assert ages["brandmeister"].startswith("Downloaded 2 h ago. Can be downloaded again after ")
    assert ages["dvref"].startswith("Not downloaded yet. The last try, at ") and "saved nothing" in ages["dvref"]
    assert "Can be downloaded again after" in ages["dvref"]  # an hour after a failed try


def test_unchanged_contacts_are_not_downloaded_again(site):
    def answer(request):
        if request.headers.get("If-None-Match") == '"p1"':
            return httpx.Response(304)
        response = files()(request)
        response.headers["ETag"] = '"p1"'
        return response
    site.answer = answer
    body = {"states": [], "continents": ["North America"]}
    assert not fetch("radioid_contacts", body).json()["messages"][0]["error"]
    for p in radioid_files.CACHE_DIR.glob("*"):
        p.unlink()
    message = fetch("radioid_contacts", body).json()["messages"][0]
    assert not message["error"] and message["text"].startswith("RadioID's user list hasn't changed since ")
    assert site.seen[-1].headers.get("If-None-Match") == '"p1"'
