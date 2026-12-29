"""Export an account's data to one ZIP and bring it into another copy (codeplug/transfer.py)."""
import io
import json
import zipfile

import pytest
from fastapi.testclient import TestClient

from codeplug import repeater_db, transfer, user_files, users
from web.app import app

client = TestClient(app)


def _seed(conn, uid):
    """An account with a little of everything, plus shared lists. Made-up data (KQ9I is the upstream example)."""
    with conn:
        users.save_settings(conn, uid, {"dmr_id": 3179879, "selections": {"rr_tags": [1, 2]}})
        conn.execute("INSERT INTO custom_repeaters (user_id, mode, name, callsign, city, state, rx_freq, tx_freq, "
                     "settings, created_at, updated_at) VALUES (?, 'FM', 'Club', 'KQ9I', 'Town', 'Iowa', 146.94, "
                     "146.34, '{}', 1, 1)", (uid,))
        conn.execute("INSERT INTO codeplug_history (user_id, firmware, at, summary) VALUES (?, 'wavex', 5, '{}')", (uid,))
        conn.execute("INSERT INTO fetched_analog (callsign, state, rx_freq, tx_freq, added_by, imported_at) "
                     "VALUES ('KQ9I', 'Iowa', 147.0, 147.6, ?, datetime('now', '-2 hours'))", (uid,))
        conn.execute("INSERT INTO fetched_analog (callsign, state, rx_freq, tx_freq, added_by, imported_at) "
                     "VALUES ('KQ9I', 'Ohio', 147.3, 147.9, ?, datetime('now', '-25 hours'))", (uid,))
        conn.execute("INSERT INTO rr_freqs (added_by, ctid, county, state, rx_freq, mode, alpha, imported_at) "
                     "VALUES (?, 7, 'Polk', 'Iowa', 154.1, 'FM', 'Fire', datetime('now', '-1 hours'))", (uid,))
        conn.execute("INSERT INTO downloads (at, user_id, service, state, ok) VALUES (strftime('%s','now') - 7200, ?, "
                     "'repeaterbook', 'Iowa', 1)", (uid,))
        conn.execute("INSERT INTO repeaterbook_requests (requested_at, state, user_id) "
                     "VALUES (strftime('%s','now') - 7200, 'Iowa', ?)", (uid,))
        conn.execute("INSERT INTO uploaded_dmr (callsign, city, state, rx_freq, tx_freq, color_code, talkgroups, "
                     "imported_at) VALUES ('KQ9I', 'Town', 'Iowa', 442.0, 447.0, 1, '[]', '2026-12-01 00:00:00')")
        conn.execute("INSERT OR REPLACE INTO contacts (radio_id, callsign, name, area) VALUES (3179879, 'KQ9I', 'James', "
                     "'North America')")
        conn.execute("INSERT OR REPLACE INTO network_lists (name, value, saved_at) VALUES ('tgif', '[[1, \"One\"]]', 100)")
        conn.execute("INSERT INTO user_keys (user_id, service, value) VALUES (?, 'repeaterbook', x'00')", (uid,))
    user_files.save(conn, uid, "wavex", "my project.json", b'{"format": "x"}')


@pytest.fixture
def two_copies(tmp_path):
    """The server's database (with an account full of data) and an empty one, like a fresh laptop copy."""
    server = repeater_db.get_connection(tmp_path / "server.db")
    laptop = repeater_db.get_connection(tmp_path / "laptop.db")
    with server:
        server.execute("INSERT INTO users (id, username) VALUES (5, 'kq9i')")
    with laptop:
        laptop.execute("INSERT INTO users (id, username, is_admin) VALUES (1, 'owner', 1)")
    _seed(server, 5)
    yield server, laptop, tmp_path / "export.zip"
    server.close()
    laptop.close()


def test_an_export_brings_the_account_and_the_shared_lists_into_another_copy(two_copies):
    server, laptop, zpath = two_copies
    inside = transfer.export(server, 5, zpath)
    assert inside["own.fetched_analog"] == 2 and inside["shared.contacts"] == 1 and inside["user_files"] == 1
    names = zipfile.ZipFile(zpath).namelist()
    assert "NOTICE.txt" in names and not any("key" in n or "session" in n or "users" in n for n in names)
    assert b"password" not in zipfile.ZipFile(zpath).read("tables/user_settings.jsonl")

    result = transfer.import_(laptop, 1, zpath, admin=True)
    assert result["notes"] == []
    assert users.get_settings(laptop, 1)["dmr_id"] == 3179879
    assert [tuple(r) for r in laptop.execute("SELECT name, callsign FROM custom_repeaters WHERE user_id = 1").fetchall()] == [("Club", "KQ9I")]
    # RepeaterBook's rows keep their first download's time; one already over 24 hours old doesn't come
    assert [tuple(r) for r in laptop.execute("SELECT state, added_by FROM fetched_analog").fetchall()] == [("Iowa", 1)]
    kept = laptop.execute("SELECT imported_at FROM fetched_analog").fetchone()[0]
    assert kept == server.execute("SELECT imported_at FROM fetched_analog WHERE state = 'Iowa'").fetchone()[0]
    assert [tuple(r) for r in laptop.execute("SELECT alpha, added_by FROM rr_freqs").fetchall()] == [("Fire", 1)]
    # The RepeaterBook limits still count the server's requests
    assert [tuple(r) for r in laptop.execute("SELECT state, user_id FROM repeaterbook_requests").fetchall()] == [("Iowa", 1)]
    assert [f["name"] for f in user_files.list_files(laptop, 1)] == ["my project.json"]
    assert [tuple(r) for r in laptop.execute("SELECT callsign FROM contacts").fetchall()] == [("KQ9I",)]
    assert [tuple(r) for r in laptop.execute("SELECT callsign, added_by FROM uploaded_dmr").fetchall()] == [("KQ9I", None)]
    assert [tuple(r) for r in laptop.execute("SELECT name FROM network_lists").fetchall()] == [("tgif",)]
    assert laptop.execute("SELECT COUNT(*) FROM user_keys").fetchone()[0] == 0          # keys never travel

    again = transfer.import_(laptop, 1, zpath, admin=True)                              # twice: nothing doubled
    assert "my files" not in again["imported"] and "your repeaters" not in again["imported"]
    assert laptop.execute("SELECT COUNT(*) FROM custom_repeaters").fetchone()[0] == 1
    assert laptop.execute("SELECT COUNT(*) FROM codeplug_history").fetchone()[0] == 1
    assert laptop.execute("SELECT COUNT(*) FROM repeaterbook_requests").fetchone()[0] == 1
    assert len(user_files.list_files(laptop, 1)) == 1


def test_only_an_admin_replaces_the_shared_lists_and_a_newer_copy_keeps_its_own(two_copies):
    server, laptop, zpath = two_copies
    transfer.export(server, 5, zpath, contacts=False)
    assert "tables/shared.contacts.jsonl" not in zipfile.ZipFile(zpath).namelist()
    result = transfer.import_(laptop, 1, zpath, admin=False)
    assert "only an admin" in result["notes"][0]
    assert laptop.execute("SELECT COUNT(*) FROM uploaded_dmr").fetchone()[0] == 0
    assert laptop.execute("SELECT COUNT(*) FROM fetched_analog WHERE added_by = 1").fetchone()[0] == 1   # own: yes

    with laptop:   # this copy's Iowa list is newer than the export's: it stays
        laptop.execute("INSERT INTO uploaded_dmr (callsign, city, state, rx_freq, tx_freq, color_code, talkgroups, "
                       "imported_at) VALUES ('W1NEW', 'Town', 'Iowa', 443.0, 448.0, 1, '[]', '2026-12-20 00:00:00')")
        laptop.execute("INSERT INTO network_lists (name, value, saved_at) VALUES ('tgif', '[]', 999)")
    transfer.import_(laptop, 1, zpath, admin=True)
    assert [tuple(r) for r in laptop.execute("SELECT callsign FROM uploaded_dmr").fetchall()] == [("W1NEW",)]
    assert laptop.execute("SELECT saved_at FROM network_lists WHERE name = 'tgif'").fetchone()[0] == 999


def test_something_else_is_refused(tmp_path):
    conn = repeater_db.get_connection(tmp_path / "x.db")
    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"not a zip")
    with pytest.raises(transfer.TransferError, match="not a ZIP"):
        transfer.import_(conn, 1, bad, admin=True)
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"format": "codeplugger-export", "version": 99}))
    with pytest.raises(transfer.TransferError, match="newer CodePlugger"):
        transfer.import_(conn, 1, bad, admin=True)
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"format": "codeplugger-export", "version": 1}))
        zf.writestr("tables/user_settings.jsonl", '["user_id", "name", "value"]\n[1, {"x": 1}, "2"]\n')
    with pytest.raises(transfer.TransferError, match="can't be read"):
        transfer.import_(conn, 1, bad, admin=True)
    conn.close()


def test_export_and_import_through_the_page():
    r = client.get("/api/export?contacts=false")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    assert "codeplugger-export-" in r.headers["content-disposition"]
    manifest = json.loads(zipfile.ZipFile(io.BytesIO(r.content)).read("manifest.json"))
    assert manifest["format"] == "codeplugger-export"
    back = client.put("/api/import", content=r.content)
    assert back.status_code == 200, back.text
    assert set(back.json()) == {"imported", "notes"}
    assert client.put("/api/import", content=b"junk").status_code == 400
