"""The distance limit: town locations, grid squares and both searches."""
import io
import zipfile

import httpx
import pytest
from fastapi.testclient import TestClient

from codeplug import places, repeater_db
from web.app import app
from tests.test_uploads import RB, RID

client = TestClient(app)
TOWNS = {"VT|far": [44.0, -72.0], "VT|town": [44.4, -72.6], "VT|hill": [43.0, -73.0]}
TOWN = (44.4, -72.6)


@pytest.fixture(autouse=True)
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(repeater_db.get_connection, "__defaults__", (tmp_path / "repeaters.db",))
    monkeypatch.setattr(places, "TABLE_PATH", tmp_path / "us-places.json")
    monkeypatch.setattr(places, "_table", dict(TOWNS))


def search(kind, **limit):
    body = {"locations": [{"city": "", "state": "Vermont"}], **limit}
    return client.post(f"/api/search-{kind}", json=body)


def found(kind, **limit):
    return {r["callsign"]: r["distance_miles"] for r in search(kind, **limit).json()["repeaters"]}


def test_grid_squares_and_distances():
    assert places.grid_centre("FN42") == (42.5, -71.0)
    assert places.grid_centre("fn42IP") == (42.6458, -71.2917)
    assert places.grid_centre("FN4") is None and places.grid_centre("ZZ42") is None
    assert round(places.miles((42.3386, -71.0183), (40.6627, -73.9387))) == 190  # Boston to New York


@pytest.mark.parametrize("city,keys", [("Bow - Bow Bog Hill", ["bow", "bow bog hill"]), ("Mt. Kisco", ["mt kisco"]),
                                       ("Mount Kisco", ["mt kisco"]), ("Southboro", ["southboro", "southborough"]),
                                       ("Town, North Hill", ["town", "n hill", "hill"]), ("", []),
                                       ("East Hartland", ["e hartland", "hartland"]),
                                       ("Center Barnstead", ["center barnstead", "barnstead"]),
                                       ("Randolph Center - Vermont Technical College", ["randolph center", "randolph", "vermont technical college"])])
def test_town_names(city, keys):
    assert places._candidates(city) == keys


def test_city_neighbourhoods():
    assert places._candidates("Flushing - Queens College", "NY")[:2] == ["flushing", "new york"]
    assert "boston" in places._candidates("dorchester", "MA") and "new york" not in places._candidates("Flushing", "MA")


def test_census_files():
    def gazetteer(*rows):
        text = "USPS\tGEOID\tNAME\tALAND\tINTPTLAT\tINTPTLONG             \n" + "".join("\t".join(r) + "  \n" for r in rows)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("gaz.txt", text)
        return buf.getvalue()
    table = {}
    places.parse_gazetteer(gazetteer(("MA", "1", "Boxford CDP", "1", "42.66", "-70.98")), "place", table)
    places.parse_gazetteer(gazetteer(("MA", "2", "Boxford town", "1", "42.68", "-71.0"),
                                     ("MA", "3", "Topsfield town", "1", "42.64", "-70.95"),
                                     ("AL", "4", "Autaugaville CCD", "1", "32.45", "-86.72")), "cousub", table)
    assert table == {"MA|boxford": [42.66, -70.98], "MA|topsfield": [42.64, -70.95]}


def test_both_searches_show_distances_and_keep_what_cannot_be_placed():
    client.put("/api/data", content=RID.replace(b"442.00000,+5.000,1,,,0,0", b"442.00000,+5.000,1,,,44.5,-72.6"))
    client.put("/api/data", content=RB)
    conn = repeater_db.get_connection()
    repeater_db.insert_repeater(conn, source="pdf:x", callsign="W1ZZZ", city="Nowhere", state="Vermont",
                                rx_freq=147.0, tx_freq=147.6)
    conn.commit()
    conn.close()
    assert found("repeaters") == {"W1EEE": None, "W1FFF": None}  # no location, no distances, no download
    near = round(places.miles(TOWN, (44.5, -72.6)), 1)  # W1FFF's own coordinates; "Bare" is not a town
    far = round(places.miles(TOWN, (44.0, -72.0)), 1)
    assert found("repeaters", origin="Town, VT") == {"W1EEE": far, "W1FFF": near}
    assert found("repeaters", origin="Town, Vermont", max_miles=20) == {"W1FFF": near}
    hill = round(places.miles(TOWN, (43.0, -73.0)), 1)
    assert found("analog", origin="Town, VT") == {"W1AAA": 0.0, "W1BBB": hill, "W1ZZZ": None}
    assert found("analog", origin="Town, VT", max_miles=50) == {"W1AAA": 0.0, "W1ZZZ": None}
    assert set(found("analog", origin="FN34", max_miles=3000)) == {"W1AAA", "W1BBB", "W1ZZZ"}


@pytest.mark.parametrize("origin", ["Nowhere, VT", "Town", "Town, Narnia", "XX99"])
def test_a_place_that_cannot_be_found_is_explained(origin):
    r = search("analog", origin=origin)
    assert r.status_code == 400 and origin in r.json()["detail"]


def test_census_download_failure_is_explained(monkeypatch):
    monkeypatch.setattr(places, "_table", None)
    def fail():
        raise httpx.ConnectError("no network")
    monkeypatch.setattr(places, "_download", fail)
    r = search("repeaters", origin="Town, VT")
    assert r.status_code == 502 and "census.gov" in r.json()["detail"]
    assert search("repeaters").status_code == 200  # without a location nothing needs the table


def test_table_is_downloaded_once_and_kept(monkeypatch):
    monkeypatch.setattr(places, "_table", None)
    calls = []
    monkeypatch.setattr(places, "_download", lambda: calls.append(1) or dict(TOWNS))
    assert places.locate("Town", "VT") == TOWN
    monkeypatch.setattr(places, "_table", None)  # as after a restart
    assert places.locate("Far", "Vermont") == (44.0, -72.0) and len(calls) == 1


def test_distance_settings_are_saved():
    assert client.get("/api/settings").json()["max_miles"] == 0
    client.put("/api/settings", json={"origin": "Boxford, MA", "max_miles": 40})
    saved = client.get("/api/settings").json()
    assert (saved["origin"], saved["max_miles"]) == ("Boxford, MA", 40)
    assert client.put("/api/settings", json={"max_miles": -1}).status_code == 422


def test_unknown_distances_hidden_only_when_asked():
    from web.app import DistanceLimit, _too_far
    keep, hide = DistanceLimit(origin="FN42", max_miles=40), DistanceLimit(origin="FN42", max_miles=40, hide_unknown=True)
    assert not _too_far(None, keep) and _too_far(None, hide)
    assert _too_far(41, keep) and not _too_far(39.9, hide)
    assert not _too_far(None, DistanceLimit(origin="FN42", hide_unknown=True))  # no limit: nothing hidden
