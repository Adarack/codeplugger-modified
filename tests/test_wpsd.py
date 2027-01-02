"""Filling the hotspot boxes from a WPSD hotspot's own API."""
import functools

import httpx
import pytest
from fastapi.testclient import TestClient

from codeplug import keys, wpsd
from web.app import app

client = TestClient(app)

MODES = {"modes": [{"id": "dstar", "state": "off"}, {"id": "dmr", "state": "on"}, {"id": "ysf", "state": "off"},
                   {"id": "p25", "state": "off"}, {"id": "nxdn", "state": "on"}, {"id": "m17", "state": "off"}],
         "services": [], "listen_only": False}
MMDVMHOST = [{"Section": s, "Key": k, "Value": v} for s, k, v in (
    ("General", "Callsign", "W1TST"), ("General", "Id", "3100001"), ("General", "Duplex", "1"),
    ("Modem", "RXFrequency", "434755000"), ("Modem", "TXFrequency", "439755000"), ("DMR", "ColorCode", "1"),
    ("NXDN", "Id", "12345"), ("DMR Network", "Password", "not-for-the-page"))]
DMRGATEWAY = [{"Section": s, "Key": k, "Value": v} for s, k, v in (
    ("DMR Network 1", "Enabled", "1"), ("DMR Network 1", "Name", "BM_3102_United_States"),
    ("DMR Network 1", "TGRewrite0", "2,9,2,9,1"), ("DMR Network 1", "Password", "secret"),
    ("DMR Network 4", "Enabled", "1"), ("DMR Network 4", "Name", "TGIF_Network"),
    ("DMR Network 4", "TGRewrite0", "1,5000001,1,1,999999"), ("DMR Network 4", "TGRewrite1", "2,5000001,2,1,999999"),
    ("DMR Network 5", "Enabled", "1"), ("DMR Network 5", "Name", "SystemX_United_States"),
    ("DMR Network 5", "TGRewrite1", "1,4000001,1,1,999999"),
    ("DMR Network 2", "Enabled", "0"), ("DMR Network 2", "Name", "FreeDMR_USA"),
    ("DMR Network 2", "TGRewrite1", "1,8000001,1,1,999999"))]


def test_parse_reads_frequencies_the_radio_way_round_and_prefixes():
    got = wpsd.parse(MODES, MMDVMHOST, DMRGATEWAY)
    assert (got["radio_rx_mhz"], got["radio_tx_mhz"], got["duplex"]) == (439.755, 434.755, True)
    assert (got["callsign"], got["dmr_id"], got["nxdn_id"], got["color_code"]) == ("W1TST", 3100001, 12345, 1)
    assert got["prefixes"] == {"tgif": 5, "systemx": 4}           # the disabled FreeDMR is left out
    assert [n["network"] for n in got["networks"]] == ["brandmeister", "tgif", "systemx"]
    assert got["modes"]["nxdn"] == "on" and got["modes"]["p25"] == "off" and got["notes"] == []
    assert "secret" not in repr(got) and "not-for-the-page" not in repr(got)


def test_simplex_and_other_colour_code():
    rows = [r for r in MMDVMHOST if r["Key"] not in ("Duplex", "ColorCode")] + [
        {"Section": "General", "Key": "Duplex", "Value": "0"}, {"Section": "DMR", "Key": "ColorCode", "Value": "3"}]
    got = wpsd.parse(MODES, rows, [])
    assert (got["radio_rx_mhz"], got["radio_tx_mhz"], got["duplex"]) == (439.755, 0.0, False)
    assert "colour code 3" in got["notes"][0]


@pytest.mark.parametrize("text, want", [("10.10.2.228", "https://10.10.2.228"), ("http://wpsd.local:8080/x", "http://wpsd.local:8080"),
                                        (" https://[fd00::5] ", "https://[fd00::5]")])
def test_base_url(text, want):
    assert wpsd.base_url(text) == want


@pytest.mark.parametrize("text", ["", "ftp://x", "https://user:pw@host", "https://"])
def test_bad_addresses(text):
    with pytest.raises(wpsd.WpsdError):
        wpsd.base_url(text)


@pytest.mark.parametrize("host", ["127.0.0.1", "169.254.169.254", "localhost"])
def test_loopback_and_metadata_are_refused(host):
    with pytest.raises(wpsd.WpsdError, match="can't be used"):
        wpsd._check_host(f"https://{host}")


# WPSD's managers, as the real hotspot answers them (made-up device)
BM = {"network": "bm", "device_id": "310000001", "slots": [1, 2],
      "static": [{"tg": 93, "slot": 1, "name": "North America", "linked": True},
                 {"tg": 3125, "slot": 2, "name": "Massachusetts", "linked": True},
                 {"tg": 3181, "slot": 1, "name": "POTA"}, {"tg": 3181, "slot": 2, "name": "POTA"},
                 {"tg": 9990, "slot": 2, "name": "Parrot"}, {"tg": "x", "slot": 1}],
      "dynamic": [{"tg": 91, "slot": 2, "name": "Worldwide", "linked": True}]}
TGIF = {"network": "tgif", "static": [], "dynamic": [{"tg": 4000, "slot": 1}, {"tg": 31665, "slot": 1}]}


def test_the_hotspots_talkgroups_are_read_with_their_slots():
    got = wpsd.talkgroups({"bm": BM, "tgif": TGIF, "systemx": None})
    assert [(t["network"], t["tg"], t["slot"], t["static"]) for t in got] == [
        ("bm", 93, 1, True), ("bm", 3125, 2, True), ("bm", 3181, 1, True), ("bm", 3181, 2, True),
        ("bm", 91, 2, False), ("tgif", 31665, 1, False)]   # no parrot, unlink or bad rows
    assert got[0]["name"] == "North America"


def test_a_duplex_hotspot_uses_the_slot_the_hotspot_carries_each_talkgroup_on():
    from codeplug.builder import CodeplugBuilder
    from codeplug.models import CodeplugRequest
    def slots(tx):
        req = CodeplugRequest(dmr_id=1, callsign="W1ZZZ", city="", state="", include_hotspot=True, hotspot_freq=439.755,
                              hotspot_tx_freq=tx, hotspot_talkgroup_ids=[93, 3125], hotspot_slots={93: 1})
        return {c.tx_contact: c.timeslot for c in CodeplugBuilder(req).build([]).channels}
    duplex = slots(434.755)
    assert duplex[[n for n in duplex if "93" in n][0]] == 1 and duplex[[n for n in duplex if "3125" in n or "MA" in n][0]] == 2
    assert set(slots(0).values()) == {2}   # simplex: slot 2 always


@pytest.fixture
def hotspot(monkeypatch):
    seen = []

    def answer(request):
        seen.append(request)
        if request.headers.get("Authorization") != "Bearer good-token":
            return httpx.Response(401)
        if request.url.path == "/api/v1/manage/systemx":
            return httpx.Response(404)   # an older WPSD, or a network that's off: no talkgroups from it
        return httpx.Response(200, json={"/api/v1/dashboard/modes": MODES, "/api/v1/config/mmdvmhost": MMDVMHOST,
                                         "/api/v1/config/dmrgateway": DMRGATEWAY, "/api/v1/manage/bm": BM,
                                         "/api/v1/manage/tgif": TGIF}[request.url.path])
    monkeypatch.setattr(wpsd.httpx, "Client", functools.partial(httpx.Client, transport=httpx.MockTransport(answer)))
    monkeypatch.setattr(wpsd, "_check_host", lambda url: None)
    yield seen
    keys.save({"wpsd": ""})


def test_read_with_the_users_token_and_save_the_address(hotspot):
    assert client.post("/api/wpsd/read", json={"url": "10.0.0.9"}).json()["detail"].startswith("Save your WPSD API token")
    assert client.put("/api/keys/wpsd", json={"key": "bad-token"}).status_code == 200
    assert "refused the token" in client.post("/api/wpsd/read", json={"url": "10.0.0.9"}).json()["detail"]
    client.put("/api/keys/wpsd", json={"key": "good-token"})
    got = client.post("/api/wpsd/read", json={"url": "10.0.0.9"}).json()
    assert got["radio_rx_mhz"] == 439.755 and got["prefixes"] == {"tgif": 5, "systemx": 4}
    assert [(t["network"], t["tg"], t["slot"]) for t in got["talkgroups"]][:2] == [("bm", 93, 1), ("bm", 3125, 2)]
    assert {r.method for r in hotspot} == {"GET"} and hotspot[-1].url.host == "10.0.0.9"
    assert client.get("/api/settings").json()["wpsd_url"] == "https://10.0.0.9"
    assert client.post("/api/wpsd/read", json={}).status_code == 200                # the saved address
    assert client.get("/api/keys").json()["wpsd"] == "saved"


def test_read_hotspot_settings_is_not_wired_as_a_download():
    """The Data downloads boxes give their buttons the save/remove/download action; Read hotspot settings has its own."""
    import re
    from pathlib import Path
    page = (Path(__file__).parent.parent / "web" / "static" / "index.html").read_text()
    assert "qsa('.source button[data-act]').forEach(b => { b.onclick = () => sourceAction(b); });" in page
    button = re.search(r'<button[^>]*id="btnWpsd"[^>]*>', page).group(0)
    assert "data-act" not in button and 'onclick="readWpsd(this)"' in button
