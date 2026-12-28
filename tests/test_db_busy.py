"""Opening the database never waits for another request's write when there is nothing to change."""
import sqlite3
import time

from codeplug import repeater_db


def test_a_long_write_elsewhere_does_not_lock_out_other_requests(monkeypatch):
    repeater_db.get_connection().close()                  # schema and upgrades done once
    monkeypatch.setattr(repeater_db, "BUSY_SECONDS", 0.2, raising=False)
    writer = sqlite3.connect(str(repeater_db.DB_PATH))    # e.g. a contacts download, mid-write
    writer.execute("BEGIN IMMEDIATE")
    writer.execute("INSERT INTO migrations VALUES ('someone-else-writing')")
    try:
        start = time.monotonic()
        for _ in range(3):
            repeater_db.get_connection().close()
        assert time.monotonic() - start < 2
    finally:
        writer.rollback()
        writer.close()


def test_stale_rows_are_still_deleted_after_24_hours():
    conn = repeater_db.get_connection()
    with conn:
        conn.execute("INSERT INTO rr_freqs (added_by, ctid, county, state, kind, rx_freq, mode, imported_at) "
                     "VALUES (1, 1, 'Hampden', 'Massachusetts', 'conv', 154.43, 'FM', datetime('now', '-25 hours'))")
    conn.close()
    conn = repeater_db.get_connection()
    assert conn.execute("SELECT COUNT(*) FROM rr_freqs").fetchone()[0] == 0
    conn.close()
