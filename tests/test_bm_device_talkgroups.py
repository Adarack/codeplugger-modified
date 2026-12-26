"""BrandMeister device talkgroups: kept a day, matched by frequency. No request leaves this computer."""
import httpx

from codeplug import brandmeister


def test_device_talkgroups_are_kept_a_day(tmp_path, monkeypatch):
    monkeypatch.setattr(brandmeister, "_DEVICE_TGS_CACHE", tmp_path / "tgs.json")
    monkeypatch.setattr(brandmeister, "_DEVICE_GAP", 0)
    seen = []

    def handle(self, request):
        seen.append(request.url.path)
        return httpx.Response(200, json=[{"talkgroup": 31093, "slot": 2}], request=request)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    assert brandmeister.get_device_talkgroups(310949) == [{"talkgroup": 31093, "slot": 2}]
    assert brandmeister.get_device_talkgroups(310949) == [{"talkgroup": 31093, "slot": 2}]
    assert seen == ["/v2/device/310949/talkgroup/"]
    brandmeister.get_device_talkgroups(310949, max_age=0)
    assert len(seen) == 2


def test_a_broken_cache_is_asked_again(tmp_path, monkeypatch, capsys):
    (tmp_path / "tgs.json").write_text("{nope")
    monkeypatch.setattr(brandmeister, "_DEVICE_TGS_CACHE", tmp_path / "tgs.json")
    monkeypatch.setattr(brandmeister, "_DEVICE_GAP", 0)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request",
                        lambda self, request: httpx.Response(404, request=request))
    assert brandmeister.get_device_talkgroups(5) == []
    assert "can't be read" in capsys.readouterr().out


def test_devices_match_by_callsign_and_frequency():
    index = brandmeister.build_repeater_index([
        {"id": 1, "callsign": "W1HDN", "tx": "441.5500", "rx": "446.5500"},
        {"id": 2, "callsign": "W1HDN", "tx": "443.9500", "rx": "448.9500"},
        {"id": 3, "callsign": "W1HDN", "tx": "", "rx": "x"}])
    assert [d["id"] for d in brandmeister.devices_for("w1hdn", 441.55, index)] == [1, 3]
    assert [d["id"] for d in brandmeister.devices_for("W1HDN", 442.05, index)] == [3]


def test_names_and_repeater_ids():
    assert brandmeister.base_callsign("W1HDN Torrington") == "W1HDN"
    assert brandmeister.base_callsign("N1ATP-312525") == "N1ATP"
    assert [brandmeister.is_us_repeater_id(i) for i in (310949, "312525", 3109062, 724033, 310949001, None)] == \
        [True, True, False, False, False, False]
