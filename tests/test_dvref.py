"""DVRef: talkgroup names for DMR networks and reflector lists. No request leaves this computer: DVRef is faked."""
import httpx
import pytest
from fastapi.testclient import TestClient

from codeplug import dvref, keys, repeater_db
from codeplug.builder import CodeplugBuilder
from codeplug.models import CodeplugRequest, Repeater, Talkgroup
from web.app import app

client = TestClient(app)
NETWORKS = [
    {"network": "DMR-MARC", "slug": "dmr-marc", "url": "https://dmr-marc.net/", "sponsor": "x",
     "talkgroups": [{"tg": 3100, "name": "USA Nationwide"}, {"tg": 8, "name": "Regional"}]},
    {"network": "Some Club Net", "slug": "club", "url": "https://club.example/", "sponsor": None, "talkgroups": []},
]


@pytest.fixture(autouse=True)
def site(tmp_path, monkeypatch):
    monkeypatch.setattr(repeater_db.get_connection, "__defaults__", (tmp_path / "repeaters.db",))
    monkeypatch.setattr(keys, "KEYS_PATH", tmp_path / "data" / "keys.json")
    monkeypatch.setattr(keys, "SECRET_PATH", tmp_path / "data" / "secret.key")
    monkeypatch.setattr(dvref, "_sleep", lambda seconds: None)

    class Site:
        seen: list = []
        urfd = None

        @staticmethod
        def answer(request):
            path = request.url.path
            if path == "/api/v2/dmr/networks/":
                return httpx.Response(200, json=NETWORKS)
            if path == "/api/v2/dmr/networks/club/talkgroups/":
                return httpx.Response(200, json={"talkgroups": [{"tg": 777, "name": "Club Chat"}]})
            if path == "/api/v2/urfd/reflectors/" and Site.urfd is not None:
                return httpx.Response(200, json={"status": "success", "data": {"reflectors": Site.urfd}})
            if path == "/api/v2/ysf/reflectors/":
                return httpx.Response(200, json={"results": [{"designator": "12345", "name": "YSF Room"}]})
            if path.endswith("/reflectors/"):
                return httpx.Response(200, json=[])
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


def download():
    return client.put("/api/fetch/dvref", json={}).json()["messages"]


def later(monkeypatch, seconds):
    """Move the server's clock on, past waits such as the hour between DVRef attempts."""
    from codeplug import fetchers
    now = fetchers.time.time() + seconds
    monkeypatch.setattr(fetchers.time, "time", lambda: now)


def test_download_needs_your_own_token_and_sends_it_only_to_dvref(site):
    assert download()[0]["error"] and "token" in download()[0]["text"]
    assert site.seen == []
    client.put("/api/keys/dvref", json={"key": "secret-token"})
    message = download()[0]
    assert not message["error"], message
    assert message["text"] == ("DVRef: talkgroups of 1 network downloaded now. Saved: 3 talkgroups of 2 networks, and "
                               "reflectors (1 YSF, 0 P25, 0 NXDN, 0 M17, 0 URFD for reference). Everything is saved; DVRef can be downloaded "
                               "again in a day.")
    assert {r.url.host for r in site.seen} == {"dvref.com"} and all(r.url.scheme == "https" for r in site.seen)
    assert all(r.headers["Authorization"] == "Token secret-token" for r in site.seen)
    assert all(r.headers["User-Agent"] == dvref.USER_AGENT for r in site.seen)
    assert len(site.seen) == 7  # the list, one network without talkgroups, four reflector lists, URFD
    conn = repeater_db.get_connection()
    try:
        names = repeater_db.dvref_names(conn)
        assert names["DM"] == {3100: "USA Nationwide", 8: "Regional"}  # matched by the network's label
        assert names[dvref.network_key("Some Club Net")] == {777: "Club Chat"}  # an unknown network by its name
        assert repeater_db.dvref_reflectors(conn)["ysf"] == [{"designator": "12345", "name": "YSF Room"}]
    finally:
        conn.close()


def test_downloaded_at_most_once_a_day(site):
    client.put("/api/keys/dvref", json={"key": "t"})
    download()
    site.seen.clear()
    again = download()[0]
    assert "less than a day ago" in again["text"] and site.seen == []


def test_a_redirect_or_a_pause_stops_the_download_and_keeps_what_was_saved(site, monkeypatch):
    client.put("/api/keys/dvref", json={"key": "t"})
    site.answer = staticmethod(lambda request: httpx.Response(302, headers={"Location": "https://elsewhere.example/"}))
    assert download()[0]["error"]
    assert {r.url.host for r in site.seen} == {"dvref.com"} and len(site.seen) == 1  # never followed
    site.seen.clear()
    later(monkeypatch, dvref.ATTEMPT_GAP + 1)
    site.answer = staticmethod(lambda request: httpx.Response(429, headers={"Retry-After": "120"}))
    message = download()[0]
    assert message["error"] and "too many requests" in message["text"] and len(site.seen) == 1  # not retried
    conn = repeater_db.get_connection()
    try:
        assert repeater_db.dvref_names(conn) == {}
    finally:
        conn.close()


def test_talkgroup_names_come_from_the_network_first_then_dvref_then_radioid():
    names = {"DM": {3100: "USA Nationwide"}, "BM": {91: "DVRef World"}, "NE": {8801: "DVRef NE"}}
    req = CodeplugRequest(dmr_id=1, callsign="W1ZZZ", city="", state="", name_length=16)
    marc = Repeater("W1AAA", "Aton", "Vermont", "United States", 444.0, 5.0, 1, "DMR-MARC", "on-air",
                    [Talkgroup(3100, 1, "RadioID label"), Talkgroup(3199, 1, "Only RadioID")])
    bm = Repeater("W1BBB", "Bton", "Vermont", "United States", 443.0, 5.0, 1, "BrandMeister", "on-air",
                  [Talkgroup(91, 1, "RadioID World")])
    ne = Repeater("W1CCC", "Cton", "Vermont", "United States", 442.0, 5.0, 1, "NEDECN", "on-air",
                  [Talkgroup(8801, 2, "From page")], nedecn="listed")
    builder = CodeplugBuilder(req, bm_talkgroups={91: "Worldwide"}, dvref_names=names)
    assert builder._tg_desc(marc, marc.talkgroups[0], True) == "USA Nationwide"   # DVRef before RadioID
    assert builder._tg_desc(marc, marc.talkgroups[1], True) == "Only RadioID"     # RadioID when DVRef lacks it
    assert builder._tg_desc(bm, bm.talkgroups[0], False) == "Worldwide"           # BrandMeister's own list first
    assert builder._tg_desc(ne, ne.talkgroups[0], True) == "From page"            # NEDECN's own page first
    plug = builder.build([marc, bm, ne])
    assert {c.dmr_id for c in plug.contacts} >= {3100, 3199, 91, 8801}


@pytest.mark.parametrize("answer", [
    {"count": 1, "next": None, "results": [{"network": "TGIF", "slug": "tgif", "talkgroups": [{"tg": 31665, "name": "TGIF"}]}]},
    {"tgif": {"network": "TGIF", "talkgroups": [{"tg": 31665, "name": "TGIF"}]}},          # keyed by slug
    {"version": 2, "dmr": [{"name": "TGIF", "talkgroups": {"31665": "TGIF"}}]},           # its only list
])
def test_other_layouts_dvref_might_send_are_read(answer):
    networks = [n for n in dvref._items(answer)]
    assert len(networks) == 1
    assert dvref._talkgroups(networks[0]["talkgroups"]) == [(31665, "TGIF")]


def test_an_answer_that_cannot_be_read_is_kept_with_the_reason(site, monkeypatch):
    client.put("/api/keys/dvref", json={"key": "t"})
    site.answer = staticmethod(lambda request: httpx.Response(200, json={"something": "else"}))
    message = download()[0]
    assert message["error"] and "no DMR networks" in message["text"]
    conn = repeater_db.get_connection()
    try:
        unread = conn.execute("SELECT value FROM dvref_data WHERE name = 'unread'").fetchone()[0]
        assert '"something"' in unread and "Token" not in unread  # DVRef's answer, never the token
        why = conn.execute("SELECT message FROM downloads WHERE service = 'dvref' AND ok = 0").fetchone()[0]
        assert "no DMR networks" in why
    finally:
        conn.close()
    site.answer = staticmethod(lambda request: httpx.Response(200, json=NETWORKS))
    assert "less than an hour ago" in download()[0]["text"]  # one attempt an hour, even a failed one
    later(monkeypatch, dvref.ATTEMPT_GAP + 1)
    assert not download()[0]["error"]  # a failed download doesn't count toward once a day


def test_errors_the_user_sees_are_kept_in_the_server_log(site, capsys, monkeypatch):
    import web.app
    monkeypatch.setattr(web.app, "_errors_sent", {})  # other tests' errors count toward the limit
    client.put("/api/keys/dvref", json={"key": "secret-token"})
    site.answer = staticmethod(lambda request: httpx.Response(200, json={"something": "else"}))
    download()
    assert client.post("/api/errors", json={"where": "genError", "text": "Bad\nthing\x1b[31m"}).status_code == 200
    log = capsys.readouterr().out
    lines = [l for l in log.splitlines() if l.startswith("ERROR ")]
    assert any("download dvref: DVRef sent no DMR networks" in l for l in lines)
    assert any(l.endswith("genError: Bad thing [31m") for l in lines)  # one line each, control characters gone
    assert "secret-token" not in log


@pytest.mark.parametrize("seconds", ["300", "600"])
def test_a_pause_dvref_asks_for_is_kept_and_no_request_is_made_before_it_ends(site, seconds, monkeypatch):
    from codeplug import fetchers
    client.put("/api/keys/dvref", json={"key": "t"})
    site.answer = staticmethod(lambda request: httpx.Response(429, headers={"Retry-After": seconds}))
    first = download()[0]
    assert first["error"] and "asked for a pause" in first["text"] and len(site.seen) == 1
    conn = repeater_db.get_connection()
    try:
        until = repeater_db.site_paused_until(conn, "dvref")
    finally:
        conn.close()
    assert abs(until - (fetchers.time.time() + int(seconds))) < 5
    assert client.get("/api/fetch-pauses").json()["dvref"] >= until  # the button is off at least that long
    site.seen.clear()
    site.answer = staticmethod(lambda request: httpx.Response(200, json=NETWORKS))
    again = download()[0]
    assert again["error"] and "can be downloaded again after" in again["text"] and site.seen == []  # nothing sent
    later(monkeypatch, dvref.ATTEMPT_GAP + 1)
    assert not download()[0]["error"] and site.seen  # after the pause and the hour it works


def test_requests_are_spaced_and_a_failed_try_waits_an_hour(site, monkeypatch):
    waits = []
    monkeypatch.setattr(dvref, "_sleep", waits.append)
    client.put("/api/keys/dvref", json={"key": "t"})
    assert not download()[0]["error"]
    assert len(site.seen) == 7 and len(waits) == 6 and min(waits) > dvref.SPACING - 1  # about 10 s apart
    conn = repeater_db.get_connection()
    try:  # a failed try after the day is over
        conn.execute("UPDATE downloads SET at = at - 90000")
        conn.commit()
    finally:
        conn.close()
    site.seen.clear()
    site.answer = staticmethod(lambda request: httpx.Response(500))
    assert download()[0]["error"] and len(site.seen) == 1
    assert client.get("/api/fetch-pauses").json()["dvref"] > 0  # the page turns the button off for the hour
    site.seen.clear()
    assert "less than an hour ago" in download()[0]["text"] and site.seen == []


def test_a_large_list_is_downloaded_over_several_attempts_your_networks_first(site, monkeypatch):
    many = [{"network": f"Net {i:02}", "slug": f"net{i:02}", "talkgroups": []} for i in range(12)]
    many += [{"network": "BrandMeister", "slug": "bm", "talkgroups": []},          # its own list: never asked
             {"network": "Zulu Net", "slug": "zulu", "talkgroups": []}]            # used by a saved repeater
    asked = []

    def answer(request):
        path = request.url.path
        if path == "/api/v2/dmr/networks/":
            return httpx.Response(200, json=many)
        if path.endswith("/talkgroups/"):
            slug = path.split("/")[-3]
            asked.append(slug)
            return httpx.Response(200, json=[{"tg": 1000 + len(asked), "name": f"{slug} chat"}])
        return httpx.Response(200, json=[])
    site.answer = staticmethod(answer)
    monkeypatch.setattr(dvref, "MAX_REQUESTS", 11)  # 1 list + 4 reflector lists + URFD + 5 networks an attempt
    conn = repeater_db.get_connection()
    try:
        conn.execute("INSERT INTO uploaded_dmr (callsign, city, state, country, network, rx_freq, tx_freq, color_code,"
                     " talkgroups) VALUES ('W1AW', 'Newington', 'Connecticut', 'United States', 'Zulu Net', 145.0,"
                     " 144.4, 1, '[]')")
        conn.commit()
    finally:
        conn.close()
    client.put("/api/keys/dvref", json={"key": "t"})

    first = download()[0]
    assert not first["error"] and "8 networks left" in first["text"] and "can go on after" in first["text"]
    assert asked[0] == "zulu" and "bm" not in asked and len(asked) == 5
    assert "less than an hour ago" in download()[0]["text"]       # the next part waits its hour
    for _ in range(2):
        later(monkeypatch, dvref.ATTEMPT_GAP + 1)
        download()
    assert sorted(asked) == sorted({n["slug"] for n in many} - {"bm"})  # each network asked once
    conn = repeater_db.get_connection()
    try:
        assert len(repeater_db.dvref_names(conn)) == 13                # nothing from earlier attempts was lost
        assert repeater_db.last_download(conn, "dvref")                # the round is complete
    finally:
        conn.close()
    later(monkeypatch, dvref.ATTEMPT_GAP + 1)
    assert "less than a day ago" in download()[0]["text"]


def _wrapped(data):
    """DVRef's real answers: {"status", "generated_at", "_dvref_metadata", "data"}."""
    return {"status": "success", "generated_at": "2026-12-25T22:18:22Z",
            "_dvref_metadata": {"attribution": dvref.CREDIT}, "data": data}


def test_dvrefs_real_layout_is_read():
    answer = _wrapped({"network": {"network": "DMR-MARC", "talkgroups": [{"tg": 1, "name": "Worldwide (all languages)"},
                                                                         {"tg": 3, "name": "North America"}]}})
    assert dvref._talkgroups(answer) == [(1, "Worldwide (all languages)"), (3, "North America")]
    listed = _wrapped([{"slug": "tgif-network", "name": "TGIF Network", "url": "https://tgif.network/", "sponsor": ""}])
    assert dvref._items(listed)[0]["slug"] == "tgif-network"


@pytest.mark.parametrize("dvref_name, repeater_network", [
    ("TGIF Network", "TGIF"), ("FreeDMR Network", "FreeDMR"), ("CAN-TRBO", "CAN_TRBO"), ("DMR-Plus", "DMR+"),
    ("WNY Digital", "WNY-DIGITAL.network"), ("DMR-MARC", "DMR-MARC"), ("MNTRBO", "mntrbo"),
])
def test_dvref_network_names_match_repeater_networks(dvref_name, repeater_network):
    assert dvref.network_key(dvref_name) == dvref.network_key(repeater_network)


def test_different_networks_stay_apart():
    keys_ = {dvref.network_key(n) for n in ("TGIF Network", "IPSC2", "IPSC2 DB0FEU", "FreeDMR", "DMR+", "DMR")}
    assert len(keys_) == 6


def test_saved_answers_are_read_again_without_asking_dvref(site):
    conn = repeater_db.get_connection()
    try:
        repeater_db.merge_dvref(conn, {
            "networks": [{"slug": "dmr-marc", "name": "DMR-MARC", "url": "", "sponsor": "", "talkgroups": []},
                         {"slug": "tgif-network", "name": "TGIF Network", "url": "", "sponsor": "", "talkgroups": None}],
            "reflectors": {"ysf": [{"designator": "00006"}]},
            "raw": {"/dmr/networks/dmr-marc/talkgroups/": _wrapped(
                {"network": {"network": "DMR-MARC", "talkgroups": [{"tg": 3100, "name": "USA Nationwide"}]}})}})
        assert repeater_db.dvref_names(conn) == {}            # what the first reader saved: nothing
        assert repeater_db.reread_dvref(conn) == 1
        assert repeater_db.dvref_names(conn) == {"DM": {3100: "USA Nationwide"}}
        assert repeater_db.dvref_reflectors(conn) == {"ysf": [{"designator": "00006"}]}
        assert repeater_db.dvref_round(conn) == {"dmr-marc"}  # the TGIF network is still to be asked
    finally:
        conn.close()
    assert site.seen == []


def test_reflector_lists_are_served_for_the_talkgroup_tabs():
    assert client.get("/api/reflectors").json() == {"saved": {"dstar": None}, "lists": {}, "saved_at": None}
    conn = repeater_db.get_connection()
    try:
        repeater_db.merge_dvref(conn, {"networks": [], "raw": {}, "reflectors": {
            "ysf": [{"designator": "00006", "name": "HELLAS Zone A", "country": "GR", "sponsor": "SA7SVR",
                     "description": "(YCS202)", "ipv4": "46.59.68.211", "port": 42000}],
            "p25": [{"designator": 13, "name": "P25 Digi La Plata", "country": "AR", "sponsor": None}]}})
    finally:
        conn.close()
    lists = client.get("/api/reflectors").json()["lists"]
    assert lists["ysf"] == [{"designator": "00006", "name": "HELLAS Zone A", "country": "GR", "sponsor": "SA7SVR",
                             "description": "(YCS202)"}]                         # only what the page shows
    assert lists["p25"][0]["designator"] == "13" and lists["p25"][0]["sponsor"] == ""


URFD = [{"designator": "URF270", "name": "URF270", "url": "https://urf270.example/", "country": "US", "sponsor": "W1X",
         "description": "New England", "enabled_modes": ["DMR", "YSF", "M17"], "network_type": "hosting",
         "modules": [{"module": "b", "mode": "DMR", "description": "Chat", "transcode": False},
                     {"module": "A", "mode": "All", "description": "Main", "transcode": True}]},
        {"designator": "URF999", "url": "javascript:alert(1)", "modules": "nonsense"},
        {"name": "no designator"}]


def test_urfd_reflectors_are_a_reference_list_never_channels(site):
    type(site).urfd = URFD
    client.put("/api/keys/dvref", json={"key": "secret-token"})
    assert "2 URFD for reference" in download()[0]["text"]
    asked = [r.url for r in site.seen if r.url.path == "/api/v2/urfd/reflectors/"]
    assert len(asked) == 1 and asked[0].params["include_description"] == "true"
    got = client.get("/api/urfd-reflectors").json()["reflectors"]
    assert got[0] == {"designator": "URF270", "name": "URF270", "country": "US", "sponsor": "W1X",
                      "description": "New England", "url": "https://urf270.example/", "modes": ["DMR", "YSF", "M17"],
                      "modules": [{"module": "A", "mode": "All", "description": "Main", "transcode": True},
                                  {"module": "B", "mode": "DMR", "description": "Chat", "transcode": False}]}
    assert got[1]["designator"] == "URF999" and got[1]["url"] == "" and got[1]["modules"] == []   # no script links
    assert len(got) == 2
    assert "urfd" not in client.get("/api/reflectors").json()["lists"]       # not a channel list


def test_a_missing_urfd_list_does_not_stop_the_download(site):
    """DVRef answered 404 for the URFD list on 2026-12-26: the rest is saved, and a URFD list saved before is kept."""
    conn = repeater_db.get_connection()
    try:
        repeater_db.merge_dvref(conn, {"networks": [], "reflectors": {}, "raw": {}, "urfd": URFD[:1]})
    finally:
        conn.close()

    def answer(request, before=site.answer):
        if request.url.path == "/api/v2/urfd/reflectors/":
            return httpx.Response(404)
        return before(request)
    site.answer = staticmethod(answer)
    client.put("/api/keys/dvref", json={"key": "secret-token"})
    message = download()[0]
    assert not message["error"], message
    assert "The URFD reference list wasn't updated: DVRef answered with HTTP 404." in message["text"]
    assert "Saved: 3 talkgroups of 2 networks" in message["text"]
    assert [r["designator"] for r in client.get("/api/urfd-reflectors").json()["reflectors"]] == ["URF270"]


def test_a_failed_request_is_named(site, monkeypatch):
    def answer(request):
        return httpx.Response(404) if request.url.path == "/api/v2/p25/reflectors/" else before(request)
    before = site.answer
    site.answer = staticmethod(answer)
    client.put("/api/keys/dvref", json={"key": "secret-token"})
    message = download()[0]
    assert message["error"] and message["text"] == ("DVRef has nothing at /api/v2/p25/reflectors/ (HTTP 404): it may "
                                                    "have moved or been switched off. Nothing was changed.")


def _more_networks(monkeypatch, *extra):
    monkeypatch.setitem(globals(), "NETWORKS", NETWORKS + [
        {"network": name, "slug": slug, "url": "", "sponsor": None, "talkgroups": []} for name, slug in extra])


def test_a_network_without_a_talkgroup_page_is_skipped(site, monkeypatch):
    """DVRef answered 404 for ipsc2-dl-hotspot's talkgroups on 2026-12-26: that network is skipped, the rest saved."""
    _more_networks(monkeypatch, ("IPSC2-DL-HOTSPOT", "ipsc2-dl-hotspot"), ("Zed Net", "zed"))

    def answer(request, before=site.answer):
        if request.url.path == "/api/v2/dmr/networks/zed/talkgroups/":
            return httpx.Response(200, json={"talkgroups": [{"tg": 55, "name": "Zed"}]})
        return before(request)  # ipsc2-dl-hotspot: 404
    site.answer = staticmethod(answer)
    client.put("/api/keys/dvref", json={"key": "secret-token"})
    message = download()[0]
    assert not message["error"], message
    assert "talkgroups of 3 networks downloaded now. Saved: 4 talkgroups of 3 networks" in message["text"]
    assert ("DVRef has no talkgroup page for 1 network it lists (IPSC2-DL-HOTSPOT), so it was skipped."
            in message["text"])
    assert message["text"].endswith("Everything is saved; DVRef can be downloaded again in a day.")
    conn = repeater_db.get_connection()
    try:
        assert "ipsc2-dl-hotspot" in repeater_db.dvref_round(conn)  # not asked again this round
    finally:
        conn.close()


def test_a_network_that_fails_otherwise_keeps_what_was_downloaded(site, monkeypatch):
    _more_networks(monkeypatch, ("Aaa Net", "aaa"), ("Zed Net", "zed"))

    def answer(request, before=site.answer):
        if request.url.path == "/api/v2/dmr/networks/aaa/talkgroups/":
            return httpx.Response(200, json={"talkgroups": [{"tg": 11, "name": "Aaa"}]})
        if request.url.path == "/api/v2/dmr/networks/club/talkgroups/":
            return httpx.Response(503)
        return before(request)
    site.answer = staticmethod(answer)
    client.put("/api/keys/dvref", json={"key": "secret-token"})
    message = download()[0]
    assert not message["error"], message
    assert "talkgroups of 1 network downloaded now. Saved: 3 talkgroups of 2 networks" in message["text"]
    assert "Talkgroups stopped at Some Club Net: DVRef answered with HTTP 503. 2 networks left; the download can go on" \
        in message["text"]
    assert not any(r.url.path == "/api/v2/dmr/networks/zed/talkgroups/" for r in site.seen)
