"""DSTARInfo's D-STAR reflector list, the D-STAR tab and the WaveX hotspot channels made from it.

The channel bytes were checked with wavexradio.com's wx-core.js: WX.chm.dsRoute gives 2 (module B) and WX.chm.dsRefl
gives {kind 1, num, mod} for REF001C, REF030C and REF999Z, and WX.check has nothing to say about them."""
import io
import json
import zipfile
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from codeplug import csv_export, dmr_networks, dstarinfo, repeater_db
from web.app import app

from test_wavex import REPEATERS, REQUEST, project

client = TestClient(app)

# The page's two row styles, as DSTARInfo's ListView writes them (made-up reflectors' uses)
PAGE = """<html><body><table><tr><td><table>
<tr><th>Reflector</th><th>Usage</th><th>Location</th><th>Links</th><th>Speed</th></tr>
<tr style="background-color: #E0FFFF;">
  <td><span id="ListView1_ReflectorLabel_0">REF001C</span></td>
  <td><span id="ListView1_UsageLabel_0">Worldwide &amp; Friends</span></td>
  <td><span id="ListView1_LocationLabel_0">The Cloud</span></td>
  <td><span id="ListView1_LinksLabel_0"><a href="http://ref001.dstargateway.org/">Status</a></span></td>
  <td><span id="ListView1_SpeedLabel_0"></span></td></tr>
<tr style="background-color: #FFFFFF;">
  <td><span id="ListView1_ReflectorLabel2_0">REF030C</span></td>
  <td><span id="ListView1_UsageLabel0_0">Test Statewide</span></td>
  <td><span id="ListView1_LocationLabel0_0">Atlanta, GA, United States</span></td>
  <td><span id="ListView1_LinksLabel0_0">Status</span></td>
  <td><span id="ListView1_SpeedLabel0_0">1 Gbps</span></td></tr>
<tr><td><span id="ListView1_ReflectorLabel_1">REF002A</span></td><td><span id="ListView1_UsageLabel_1"></span></td>
  <td><span id="ListView1_LocationLabel_1"></span></td></tr>
<tr><td><span id="ListView1_ReflectorLabel2_1">XLX000A</span></td><td><span id="ListView1_UsageLabel0_1">Not a REF</span></td></tr>
<tr><td><span id="ListView1_ReflectorLabel_2">REF001C</span></td><td><span id="ListView1_UsageLabel_2">Again</span></td></tr>
</table></td></tr></table></body></html>"""


@pytest.fixture(autouse=True)
def site(tmp_path, monkeypatch):
    monkeypatch.setattr(repeater_db.get_connection, "__defaults__", (tmp_path / "repeaters.db",))

    class Site:
        seen: list = []
        status = 200
        page = PAGE
    fake = Site()
    fake.seen = []

    def handle(self, request):
        fake.seen.append(request)
        if request.url.host == "apps.dstarinfo.com" and request.url.path == "/reflectors.aspx":
            response = httpx.Response(fake.status, text=fake.page, headers={"Retry-After": "600"})
        else:
            response = httpx.Response(404)
        response.request = request
        return response
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    return fake


def fetch():
    resp = client.put("/api/fetch/dstarinfo", json={})
    assert resp.status_code == 200, resp.text
    return resp.json()["messages"][0]


def test_both_row_styles_are_read_and_only_numbered_ref_modules_kept():
    assert dstarinfo.parse(PAGE) == [
        {"designator": "REF001C", "name": "Worldwide & Friends", "country": "The Cloud", "sponsor": "DSTARInfo",
         "description": "The Cloud"},
        {"designator": "REF030C", "name": "Test Statewide", "country": "United States", "sponsor": "DSTARInfo",
         "description": "Atlanta, GA, United States"},
        {"designator": "REF002A", "name": "", "country": "", "sponsor": "DSTARInfo", "description": ""},
    ]
    with pytest.raises(dmr_networks.NetworkListError):
        dstarinfo.parse("<html>Under maintenance</html>")


def test_the_list_is_downloaded_once_a_day_without_a_key_and_fills_the_dstar_tab(site):
    message = fetch()
    assert message == {"text": "3 D-STAR reflector modules saved from DSTARInfo, for the D-STAR tab under Talkgroups.",
                       "error": False}
    assert [r.url.host for r in site.seen] == ["apps.dstarinfo.com"]
    assert "dstarinfo.com" not in site.seen[0].headers.get("User-Agent", "").lower()  # the app's own name
    got = client.get("/api/reflectors").json()
    assert [r["designator"] for r in got["lists"]["dstar"]] == ["REF001C", "REF030C", "REF002A"]
    assert got["saved"]["dstar"]
    again = fetch()
    assert not again["error"] and "less than a day ago" in again["text"]
    assert len(site.seen) == 1


def test_a_refusal_keeps_the_pause_and_changes_nothing(site):
    site.status = 429
    message = fetch()
    assert message["error"] and "too many requests" in message["text"]
    assert "dstarinfo" in client.get("/api/fetch-pauses").json()
    assert "dstar" not in client.get("/api/reflectors").json()["lists"]


def test_an_unreadable_page_changes_nothing(site):
    site.page = "<html>Under maintenance</html>"
    message = fetch()
    assert message["error"] and "no reflectors this app could read" in message["text"]


def generate(**changes):
    with patch("web.app._repeaters_in", return_value=REPEATERS):
        resp = client.post("/api/generate", json={**REQUEST, **changes})
    assert resp.status_code == 200, resp.text
    return zipfile.ZipFile(io.BytesIO(resp.content))


def test_ticked_reflectors_become_wavex_hotspot_channels_linked_through_module_b(site):
    fetch()
    zf = generate(firmware="wavex", wavex_project=project(), reflectors={"dstar": ["REF030C", "REF001C", "REF404Z"]})
    out = json.loads(zf.read("wavex_project.json"))
    zone, = [z for z in out["zones"] if z["name"] == "HS D-STAR"]
    first, second = [out["records"][i] for i in zone["members"]]       # in the list's order; unknown ones dropped
    assert first["name"] == "REF001C Worldw" and second["name"].startswith("REF030C Test")
    for r in first, second:
        assert r["mode"] == 8 and r["rx"] == r["tx"] == 433_550_000 and r["power"] == csv_export.WAVEX_POWER["Low"]
        assert r["rxTone"] == r["txTone"] == 0                           # no repeater callsign: the radio's own
    v = 1 | 1 << 10 | 3 << 12                                             # REF, 001, module C
    assert first["x"] == {"f26": 0, "f28": 0x80, "s35": [2, v & 255, v >> 8, 0, 0]}
    assert not any(t["type"] == "D-STAR" for t in out["talkgroupNames"])
    readme = zf.read("README.txt").decode()
    assert "HS D-STAR: 2 hotspot channels" in readme and "RPT1 module B" in readme
    assert "Compilation Copyright DSTARInfo" in readme


def test_module_bit_16_goes_in_f28():
    rec = csv_export.wavex_mode_record("dstar", {"designator": "REF999Z", "name": "Edge"}, 433_550_000)
    v = 999 | 1 << 10 | 26 << 12
    assert v > 0xFFFF and rec["x"]["f28"] == 0x80 | 0x20 and rec["x"]["s35"][1:3] == [v & 255, v >> 8 & 255]
    for bad in ("REF000A", "REF01C", "XLX001A", "REF001", ""):
        assert csv_export.wavex_mode_record("dstar", {"designator": bad}, 433_550_000) is None, bad


def test_dstar_reflectors_are_left_out_of_the_factory_files(site):
    fetch()
    zf = generate(reflectors={"dstar": ["REF001C"]})
    assert "HS D-STAR" not in zf.read("zones.csv").decode()
