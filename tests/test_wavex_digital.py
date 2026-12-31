"""RepeaterBook's P25, NXDN, YSF, D-STAR and M17 repeaters in the WaveX export, with each mode's own settings kept
as WaveX 1.7 keeps them (checked against wavexradio.com's wx-core.js getters: nacRx, ranRx, dgidTx/Rx, dsRoute, dsRpt,
can)."""
import json

from codeplug import repeater_db
from codeplug.csv_export import _b40, wavex_repeater_record
from tests.test_wavex import client, generate, project  # noqa: F401  (client is a fixture)


def row(mode, **settings):
    return {"mode": mode, "callsign": "W1ABC", "city": "Town", "state": "Massachusetts", "rx_freq": 442.3,
            "tx_freq": 447.3, "settings": settings}


def test_p25_nac_in_both_tone_fields():
    rec, note = wavex_repeater_record(row("P25", nac="293"), "W1ABC Town")
    assert (rec["mode"], rec["rxTone"], rec["txTone"], rec["tg"], rec["x"]["f28"]) == (3, 0x8000 | 0x293, 0x8000 | 0x293, 1, 0x80)
    assert note == ""
    rec, note = wavex_repeater_record(row("P25", nac="$f7e"), "x")
    assert rec["rxTone"] == 0x8000 | 0xF7E
    rec, note = wavex_repeater_record(row("P25"), "x")
    assert (rec["rxTone"], rec["x"], "no NAC" in note) == (0, None, True)


def test_nxdn_ran_plus_one_in_two_bytes():
    rec, _ = wavex_repeater_record(row("NXDN", ran="5"), "x")
    assert (rec["mode"], rec["rxTone"], rec["txTone"]) == (2, 6 | 6 << 8, 0)
    assert wavex_repeater_record(row("NXDN", ran="64"), "x")[0]["x"] is None      # out of range: the radio's own


def test_ysf_dg_ids():
    rec, note = wavex_repeater_record(row("YSF", dgid_up="10", dgid_down="20"), "x")
    assert (rec["mode"], rec["tg"], rec["rxTone"], note) == (6, 10, 20, "")
    assert wavex_repeater_record(row("YSF", dgid_up="0"), "x")[0]["tg"] == 100      # DG-ID 00
    assert "no DG-ID" in wavex_repeater_record(row("YSF"), "x")[1]


def test_dstar_repeater_call_and_module():
    r = {**row("DSTAR"), "rx_freq": 145.13, "tx_freq": 144.53}
    rec, note = wavex_repeater_record(r, "x")
    v = _b40("W1ABC")
    assert (rec["mode"], rec["rxTone"], rec["txTone"], rec["x"]["s35"]) == (8, v % 65536, v // 65536 % 65536, [3, 0, 0, 0, v >> 32 & 255])
    assert "module C" in note
    assert wavex_repeater_record({**r, "rx_freq": 441.0}, "x")[0]["x"]["s35"][0] == 2   # 70 cm: B
    assert wavex_repeater_record({**r, "callsign": "TOOLONGCALL"}, "x")[0] is None


def test_m17_can():
    rec, _ = wavex_repeater_record(row("M17", can="3"), "x")
    assert (rec["mode"], rec["rxTone"], rec["x"]["f28"]) == (7, 4, 0x80)


DIGITAL = [{"mode": "P25", "callsign": "W1P25", "city": "Boston", "state": "Massachusetts", "rx_freq": 443.1,
            "tx_freq": 448.1, "settings": {"nac": "293"}},
           {"mode": "DSTAR", "callsign": "W1DST", "city": "Hartford", "state": "Connecticut", "rx_freq": 145.13,
            "tx_freq": 144.53, "settings": {}}]


def test_ticked_repeaters_get_a_zone_per_state_and_mode(client):
    resp, zf = generate(client, firmware="wavex", wavex_project=project(), selected_digital=DIGITAL)
    out = json.loads(zf.read("wavex_project.json"))
    zones = {z["name"]: [out["records"][i]["name"] for i in z["members"]] for z in out["zones"]}
    assert zones["MA P25"] == ["W1P25 BST4431"] and zones["CT D-STAR"][0].startswith("W1DST HRT")
    readme = zf.read("README.txt").decode()
    assert "MA P25: 1 RepeaterBook repeaters" in readme and "module C" in readme
    # analog-only export: none
    resp, zf = generate(client, firmware="wavex", wavex_project=project(), selected_digital=DIGITAL, export="analog")
    assert "MA P25" not in {z["name"] for z in json.loads(zf.read("wavex_project.json"))["zones"]}


def test_factory_export_ignores_them(client):
    resp, zf = generate(client, selected_digital=DIGITAL)
    assert resp.status_code == 200 and all("P25" not in n for n in zf.namelist())


def test_search_digital_lists_repeaterbooks_other_modes(client):
    conn = repeater_db.get_connection()
    with conn:
        conn.execute("DELETE FROM fetched_digital")
    repeater_db.replace_state(conn, "repeaterbook_api", "Vermont", [
        {"callsign": "W1FM", "city": "A", "state": "Vermont", "country": "US", "rx_freq": 146.94, "tx_freq": 146.34, "ctcss_encode": "100.0"},
        {"callsign": "W1DMR", "city": "B", "state": "Vermont", "country": "US", "rx_freq": 442.0, "tx_freq": 447.0, "mode": "DMR", "settings": {"color_code": 1}},
        {"callsign": "W1NX", "city": "C", "state": "Vermont", "country": "US", "rx_freq": 442.5, "tx_freq": 447.5, "mode": "NXDN", "settings": {"ran": "1"}}])
    conn.close()
    got = client.post("/api/search-digital", json={"locations": [{"city": "", "state": "Vermont"}]}).json()
    assert [(r["mode"], r["callsign"], r["settings"]) for r in got["repeaters"]] == [("NXDN", "W1NX", {"ran": "1"})]
    assert "Vermont" in got["repeaterbook_until"]


def test_other_digital_details_in_the_readme(client):
    rows = [{**DIGITAL[0], "details": {"use": "OPEN", "emcomm": ["ARES"], "nodes": {"EchoLink": "1234"},
                                       "rb_id": "77", "rb_state_id": "25"}}]
    resp, zf = generate(client, firmware="wavex", wavex_project=project(), selected_digital=rows)
    readme = zf.read("README.txt").decode()
    assert "- W1P25 P25 443.1000 Boston, Massachusetts: Open; ARES; EchoLink 1234" in readme
    assert "details.php?state_id=25&ID=77" in readme


def test_dstar_module_from_radioid_is_used():
    rec, note = wavex_repeater_record({**row("DSTAR", module="B"), "rx_freq": 145.13, "tx_freq": 144.53}, "x")
    assert (rec["x"]["s35"][0], note) == (2, "")


def test_listed_talk_group_is_used_for_p25_and_nxdn():
    assert wavex_repeater_record(row("P25", nac="293", tg="10200"), "x")[0]["tg"] == 10200
    assert wavex_repeater_record(row("NXDN", ran="1", tg="99999"), "x")[0]["tg"] == 1     # out of range: talk group 1


def test_one_site_with_two_bands_gets_two_names(client):
    rows = [{"mode": "DSTAR", "callsign": "W1IXU", "city": "Bristol", "state": "Connecticut", "rx_freq": f, "tx_freq": t,
             "settings": {"module": m}} for f, t, m in ((145.14, 145.74, "C"), (448.375, 453.375, "B"))]
    resp, zf = generate(client, firmware="wavex", wavex_project=project(), selected_digital=rows)
    out = json.loads(zf.read("wavex_project.json"))
    zone = next(z for z in out["zones"] if z["name"] == "CT D-STAR")
    assert sorted(out["records"][i]["name"] for i in zone["members"]) == ["W1IXU BRS14514", "W1IXU BRS44837"]
    assert sorted(out["records"][i]["x"]["s35"][0] for i in zone["members"]) == [2, 3]   # modules B and C
