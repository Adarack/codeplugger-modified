"""Each codeplug is compared with the last one for the same firmware, and big drops are flagged."""
import json

from codeplug import history, repeater_db
from tests.test_user_files import client, generate


def clear():
    conn = repeater_db.get_connection()
    with conn:
        conn.execute("DELETE FROM codeplug_history")
    conn.close()


def test_compare_flags_big_drops_and_lists_zones():
    before = {"zones": 29, "dmr": 220, "fm": 61, "nxdn": 5, "contacts": 0, "zone_names": ["MA 2m FM", "BM Local", "Old"]}
    after = {"zones": 14, "dmr": 218, "fm": 0, "nxdn": 5, "contacts": 0, "zone_names": ["BM Local", "New"]}
    d = history.compare(before, after)
    assert d["changes"] == {"zones": [29, 14], "dmr": [220, 218], "fm": [61, 0]}
    assert d["warnings"] == ["Zones fell from 29 to 14.", "No FM channels now: the last one had 61."]
    assert (d["zones_gone"], d["zones_added"]) == (["MA 2m FM", "Old"], ["New"])
    # small changes are listed, not flagged
    assert history.compare({"zones": 10, "dmr": 20}, {"zones": 8, "dmr": 16})["warnings"] == []


def test_each_codeplug_is_compared_with_the_last_for_its_firmware():
    clear()
    assert client.get("/api/codeplug-history/last?firmware=factory").json() == {"last": None}
    first = generate()
    assert "X-Codeplug-Changes" not in first.headers          # nothing to compare with yet
    last = client.get("/api/codeplug-history/last?firmware=factory").json()["last"]
    assert last["dmr"] >= 1 and last["fm"] == 1 and last["zones"] >= 1
    same = json.loads(generate().headers["X-Codeplug-Changes"])
    assert same["changes"] == {} and same["warnings"] == []
    no_fm = json.loads(generate(selected_analog=[]).headers["X-Codeplug-Changes"])
    assert no_fm["changes"]["fm"] == [1, 0] and "No FM channels now: the last one had 1." in no_fm["warnings"]
    assert client.get("/api/codeplug-history/last?firmware=wavex").json() == {"last": None}  # kept apart
    assert client.get("/api/codeplug-history/last?firmware=other").status_code == 422


def test_only_the_last_twenty_are_kept(monkeypatch):
    clear()
    monkeypatch.setattr(history, "KEEP", 2)
    for _ in range(4):
        generate()
    conn = repeater_db.get_connection()
    assert conn.execute("SELECT count(*) FROM codeplug_history").fetchone()[0] == 2
    conn.close()
