"""
Local repeater database — SQLite-backed, multi-source.

No repeater data is included with the program. The database starts empty and is
filled by the user: from lists they upload on the web page, from the sites they
have access to (fetchers.py), or from PDF directories (import_data.py).

Queried by state for analog repeater search.
"""

import json
import time
from datetime import datetime, timezone
import sqlite3
import pathlib
from dataclasses import dataclass, field
from typing import Optional

from .continents import continent_of

from .models import Repeater, Talkgroup
from .paths import DATA_DIR
DB_PATH = DATA_DIR / "repeaters.db"


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------

_SCHEMA = """
CREATE TABLE IF NOT EXISTS repeaters (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    source        TEXT    NOT NULL,        -- e.g. 'pdf:iowa_rc'
    callsign      TEXT,
    city          TEXT,
    state         TEXT,
    country       TEXT    DEFAULT 'United States',
    rx_freq       REAL    NOT NULL,        -- MHz — what user receives (repeater TX)
    tx_freq       REAL    NOT NULL,        -- MHz — what user transmits (repeater RX)
    ctcss_encode  TEXT,                   -- PL tone as string e.g. '131.8', or NULL
    mode          TEXT    DEFAULT 'FM',   -- FM, DMR, Fusion, P25, DSTAR, APRS
    notes         TEXT,
    imported_at   TEXT    DEFAULT (datetime('now'))
);

-- (its unique key, which includes the account that uploaded a row, is made in get_connection)

CREATE INDEX IF NOT EXISTS idx_state       ON repeaters(state);
CREATE INDEX IF NOT EXISTS idx_mode        ON repeaters(mode);
CREATE INDEX IF NOT EXISTS idx_rx_freq     ON repeaters(rx_freq);

CREATE TABLE IF NOT EXISTS uploaded_dmr (
    callsign      TEXT    NOT NULL,
    city          TEXT    NOT NULL,
    state         TEXT    NOT NULL,
    country       TEXT,
    rx_freq       REAL    NOT NULL,
    tx_freq       REAL    NOT NULL,
    color_code    INTEGER NOT NULL,
    talkgroups    TEXT    NOT NULL,        -- JSON [[timeslot, id, name], ...]
    imported_at   TEXT    DEFAULT (datetime('now')),
    PRIMARY KEY (callsign, rx_freq, tx_freq, color_code, state, city)
);

-- People from RadioID's user list, for the radio's contact list.
CREATE TABLE IF NOT EXISTS contacts (
    radio_id      INTEGER PRIMARY KEY,
    callsign      TEXT    NOT NULL,
    name          TEXT,
    city          TEXT,
    state         TEXT,
    country       TEXT,
    imported_at   TEXT    DEFAULT (datetime('now'))
);

-- The page's own settings, such as the DMR ID and chosen states. Values are JSON.
CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT NOT NULL);  -- before accounts; read once

-- Accounts. Repeater lists are shared; settings and keys belong to one account (see users.py).
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY,
    username      TEXT    NOT NULL UNIQUE COLLATE NOCASE,
    email         TEXT    COLLATE NOCASE,
    password_hash TEXT,                    -- none for accounts that sign in through Authentik only
    is_admin      INTEGER NOT NULL DEFAULT 0,
    disabled      INTEGER NOT NULL DEFAULT 0,
    source        TEXT    NOT NULL DEFAULT 'local',   -- 'local' or 'authentik'
    created_at    TEXT    DEFAULT (datetime('now'))
);
-- A short summary of each codeplug generated (zones, channels by mode, contacts), to compare the next one with.
CREATE TABLE IF NOT EXISTS codeplug_history (
    id       INTEGER PRIMARY KEY,
    user_id  INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    firmware TEXT    NOT NULL,
    at       REAL    NOT NULL,
    summary  TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS codeplug_history_user ON codeplug_history (user_id, firmware, at);
CREATE TABLE IF NOT EXISTS user_settings (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name    TEXT    NOT NULL,
    value   TEXT    NOT NULL,
    PRIMARY KEY (user_id, name)
);
CREATE TABLE IF NOT EXISTS sessions (
    token      TEXT    PRIMARY KEY,         -- SHA-256 of the cookie's value, never the value itself
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at REAL    NOT NULL,
    last_seen  REAL    NOT NULL
);
CREATE TABLE IF NOT EXISTS user_keys (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    service TEXT    NOT NULL,
    value   BLOB    NOT NULL,              -- encrypted with the server's secret (keys.py)
    PRIMARY KEY (user_id, service)
);

-- DMR IDs the user looked up, so that asking again needs no download.
CREATE TABLE IF NOT EXISTS own_ids (
    radio_id INTEGER PRIMARY KEY, callsign TEXT, name TEXT, city TEXT, state TEXT
);

-- The NXDN IDs RadioID listed for a call sign looked up (a JSON list, maybe empty), so asking again needs no download.
CREATE TABLE IF NOT EXISTS own_nxdn (
    callsign TEXT PRIMARY KEY, nxdn_ids TEXT NOT NULL, checked_at REAL NOT NULL
);

-- RepeaterBook API results. Kept apart because they expire.
CREATE TABLE IF NOT EXISTS fetched_analog (
    id            INTEGER PRIMARY KEY,
    source        TEXT    DEFAULT 'api:repeaterbook',
    callsign      TEXT,
    city          TEXT,
    state         TEXT,
    country       TEXT,
    rx_freq       REAL    NOT NULL,
    tx_freq       REAL    NOT NULL,
    ctcss_encode  TEXT,
    mode          TEXT    DEFAULT 'FM',
    notes         TEXT    DEFAULT '',
    imported_at   TEXT    DEFAULT (datetime('now'))
);

-- RepeaterBook's digital repeaters (DMR, P25, NXDN, YSF, D-STAR, M17), from the same request as the analog ones and
-- deleted with them after 24 hours. settings: the mode's own values (color code, NAC, DG-ID ...) as JSON.
CREATE TABLE IF NOT EXISTS fetched_digital (
    id            INTEGER PRIMARY KEY,
    callsign      TEXT,
    city          TEXT,
    state         TEXT,
    country       TEXT,
    rx_freq       REAL    NOT NULL,
    tx_freq       REAL    NOT NULL,
    mode          TEXT    NOT NULL,
    settings      TEXT    NOT NULL DEFAULT '{}',
    lat           REAL,
    lon           REAL,
    imported_at   TEXT    DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_fetched_digital_state ON fetched_digital(state, mode);

-- RadioID's P25, NXDN and D-STAR repeaters, from the same download as its DMR ones and kept like them.
-- settings: nac, ran or module, as JSON.
CREATE TABLE IF NOT EXISTS radioid_digital (
    id            INTEGER PRIMARY KEY,
    callsign      TEXT,
    city          TEXT,
    state         TEXT,
    country       TEXT,
    rx_freq       REAL    NOT NULL,
    tx_freq       REAL    NOT NULL,
    mode          TEXT    NOT NULL,
    settings      TEXT    NOT NULL DEFAULT '{}',
    lat           REAL,
    lon           REAL,
    imported_at   TEXT    DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_radioid_digital_state ON radioid_digital(state, mode);
-- The field names (never the data) of a site's last answer, to see what it sends.
CREATE TABLE IF NOT EXISTS site_fields (
    site     TEXT PRIMARY KEY,
    fields   TEXT NOT NULL,
    seen_at  REAL NOT NULL
);

-- RepeaterBook request limits. Stored so that a restart does not reset them.
-- DVRef's DMR networks and their talkgroups, and its reflector lists, replaced on each download.
-- DVRef's data is CC BY 4.0, so it is shared and kept until the next download. raw: DVRef's answers as sent.
CREATE TABLE IF NOT EXISTS dvref_talkgroups (
    network_key   TEXT    NOT NULL,
    network       TEXT    NOT NULL,
    tg            INTEGER NOT NULL,
    name          TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_dvref_talkgroups ON dvref_talkgroups(network_key, tg);
CREATE TABLE IF NOT EXISTS dvref_data (
    name          TEXT    PRIMARY KEY,
    value         TEXT    NOT NULL
);
-- Other DMR networks' talkgroup lists (dmr_networks.py), shared and replaced on each download: name is "tgif",
-- "systemx", "freestar_reflectors" or "freestar_etag"; value is JSON.
CREATE TABLE IF NOT EXISTS network_lists (
    name          TEXT    PRIMARY KEY,
    value         TEXT    NOT NULL,
    saved_at      REAL    NOT NULL
);
-- NEDECN's repeater list, replaced on each download. Talkgroups are JSON [[timeslot, id, name], ...].
CREATE TABLE IF NOT EXISTS nedecn_repeaters (
    callsign      TEXT    NOT NULL,
    city          TEXT    NOT NULL,
    state         TEXT    NOT NULL,
    rx_freq       REAL    NOT NULL,
    tx_freq       REAL    NOT NULL,
    color_code    INTEGER NOT NULL,
    lat           REAL,
    lon           REAL,
    talkgroups    TEXT    NOT NULL,
    page          TEXT    DEFAULT '',
    imported_at   TEXT    DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS repeaterbook_requests (requested_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS repeaterbook_pause (id INTEGER PRIMARY KEY CHECK (id = 1), until REAL NOT NULL);
-- A pause another site asked for (HTTP 429 with Retry-After), kept across restarts: no request before it ends.
CREATE TABLE IF NOT EXISTS site_pause (site TEXT PRIMARY KEY, until REAL NOT NULL);

-- Every download from a site: who asked, and whether something was saved.
CREATE TABLE IF NOT EXISTS downloads (
    at      REAL    NOT NULL,
    user_id INTEGER,
    service TEXT    NOT NULL,
    state   TEXT    NOT NULL DEFAULT '',
    ok      INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS migrations (name TEXT PRIMARY KEY);

-- GMRS repeaters from the myGMRS.com KML exports each user uploads (mygmrs.py), one state a file. Only the account
-- that uploaded them sees them. Tones are the codeplug's spelling ("110.9", "D413N", "None").
CREATE TABLE IF NOT EXISTS gmrs_repeaters (
    id            INTEGER PRIMARY KEY,
    added_by      INTEGER NOT NULL,
    state         TEXT    NOT NULL,
    mygmrs_id     INTEGER,
    name          TEXT    NOT NULL,
    rx_freq       REAL    NOT NULL,
    tx_freq       REAL    NOT NULL,
    rx_tone       TEXT    NOT NULL DEFAULT 'None',
    tx_tone       TEXT    NOT NULL DEFAULT 'None',
    rx_tone_text  TEXT    NOT NULL DEFAULT '',
    tx_tone_text  TEXT    NOT NULL DEFAULT '',
    status        TEXT    NOT NULL DEFAULT '',
    access        TEXT    NOT NULL DEFAULT '',
    updated       TEXT    NOT NULL DEFAULT '',
    notes         TEXT    NOT NULL DEFAULT '',
    lat           REAL,
    lon           REAL,
    imported_at   TEXT    DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_gmrs_owner ON gmrs_repeaters(added_by, state);

-- RadioReference frequencies (radioreference.py), downloaded with each user's own RadioReference login: only that
-- account sees them, and they are deleted after 24 hours. Receive only. kind: conv (a conventional frequency) or
-- trunk (a trunked system's control channel, for WaveX). mode: FM, FMN, AM, DMR, P25, NXDN.
CREATE TABLE IF NOT EXISTS rr_freqs (
    id            INTEGER PRIMARY KEY,
    added_by      INTEGER NOT NULL,
    ctid          INTEGER NOT NULL,
    county        TEXT    NOT NULL DEFAULT '',
    state         TEXT    NOT NULL,
    source        TEXT    NOT NULL DEFAULT '',
    category      TEXT    NOT NULL DEFAULT '',
    subcategory   TEXT    NOT NULL DEFAULT '',
    kind          TEXT    NOT NULL DEFAULT 'conv',
    fid           INTEGER,
    rx_freq       REAL    NOT NULL,
    input         REAL,
    mode          TEXT    NOT NULL,
    tone          TEXT    NOT NULL DEFAULT '',
    nac           TEXT    NOT NULL DEFAULT '',
    ran           INTEGER,
    tone_text     TEXT    NOT NULL DEFAULT '',
    alpha         TEXT    NOT NULL DEFAULT '',
    descr         TEXT    NOT NULL DEFAULT '',
    tags          TEXT    NOT NULL DEFAULT '',
    enc           INTEGER NOT NULL DEFAULT 0,
    color_code    TEXT    NOT NULL DEFAULT '',
    tg            TEXT    NOT NULL DEFAULT '',
    slot          TEXT    NOT NULL DEFAULT '',
    system        TEXT    NOT NULL DEFAULT '',
    updated       TEXT    NOT NULL DEFAULT '',
    lat           REAL,
    lon           REAL,
    imported_at   TEXT    DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_rr_owner ON rr_freqs(added_by, state, ctid);

-- RadioReference's lists that are the same for everyone and hardly change: each state's counties ("counties:<state>")
-- and the tag names ("tags"), as JSON. Not frequency data; kept until RR_LIST_DAYS old, then asked again with a login.
CREATE TABLE IF NOT EXISTS rr_lists (
    name     TEXT PRIMARY KEY,
    value    TEXT NOT NULL,
    saved_at REAL NOT NULL
);

-- Repeaters each user adds by hand, of any mode (FM, DMR, P25, NXDN, YSF, DSTAR, M17, GMRS). Only their own account
-- sees them. settings: the mode's own values as JSON (tones, color code, network, talkgroups, NAC, RAN, DG-IDs ...).
CREATE TABLE IF NOT EXISTS custom_repeaters (
    id          INTEGER PRIMARY KEY,
    user_id     INTEGER NOT NULL,
    mode        TEXT    NOT NULL,
    name        TEXT    NOT NULL,
    callsign    TEXT    NOT NULL DEFAULT '',
    city        TEXT    NOT NULL DEFAULT '',
    state       TEXT    NOT NULL,
    rx_freq     REAL    NOT NULL,
    tx_freq     REAL    NOT NULL,
    settings    TEXT    NOT NULL DEFAULT '{}',
    created_at  REAL    NOT NULL,
    updated_at  REAL    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_custom_owner ON custom_repeaters(user_id, state, mode);

-- Each account's own files (user_files.py): generated codeplugs and uploaded radio files, kept on disk
CREATE TABLE IF NOT EXISTS user_files (
    id         INTEGER PRIMARY KEY,
    user_id    INTEGER NOT NULL,
    name       TEXT    NOT NULL,
    kind       TEXT    NOT NULL,
    size       INTEGER NOT NULL,
    created_at REAL    NOT NULL,
    note       TEXT    NOT NULL DEFAULT '',
    stored     TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_user_files_user ON user_files(user_id);
"""


def _add_column(conn: sqlite3.Connection, table: str, column: str, kind: str = "TEXT DEFAULT ''") -> None:
    """Upgrade a database made by an earlier version."""
    if column not in {c["name"] for c in conn.execute(f"PRAGMA table_info({table})")}:
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
        except sqlite3.OperationalError as e:  # another request added it first
            if "duplicate column" not in str(e):
                raise


# How long a request waits for another one's write (a contacts download writes tens of thousands of rows) before
# giving up with "database is locked". SQLite's own default is 5 seconds.
BUSY_SECONDS = 30.0


def _write_if(conn: sqlite3.Connection, table: str, where: str, write: str) -> None:
    """Run `write` only when a row of `table` matches `where`: even a write that changes nothing waits for the
    database's one write lock, and this runs for every request."""
    if conn.execute(f"SELECT 1 FROM {table} WHERE {where} LIMIT 1").fetchone():
        conn.execute(write)


def get_connection(db_path: pathlib.Path = DB_PATH) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=BUSY_SECONDS)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)  # every statement is IF NOT EXISTS
    _add_column(conn, "uploaded_dmr", "network")
    _add_column(conn, "repeaterbook_requests", "state")
    _add_column(conn, "downloads", "message")  # what the user was told (why it failed; RadioReference: what was left out); never a key
    for table in ("repeaters", "uploaded_dmr"):  # the account that uploaded a row; none for a site's download
        _add_column(conn, table, "added_by", "INTEGER")
    # A repeater is kept once per account that uploaded it (RepeaterBook's are private); an older key without the
    # account would drop a second account's copy.
    conn.execute("DROP INDEX IF EXISTS idx_repeater_key")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_repeater_key_owner ON repeaters"
                 "(rx_freq, tx_freq, COALESCE(callsign,''), COALESCE(state,''), COALESCE(added_by, 0))")
    _add_column(conn, "users", "external_id", "TEXT")  # the Authentik account linked to this one
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_external ON users(external_id)")
    # Contacts are saved by area: the state or the continent they were downloaded for
    _add_column(conn, "contacts", "area")
    # RepeaterBook's details for each repeater, as JSON (receive tone, use, landmark, emergency flags, nodes, notes ...)
    for table in ("fetched_analog", "fetched_digital"):
        _add_column(conn, table, "details", "TEXT DEFAULT '{}'")
    _write_if(conn, "contacts", "area = '' OR area IS NULL",
              "UPDATE contacts SET area = COALESCE(state, '') WHERE area = '' OR area IS NULL")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_contacts_area ON contacts(area)")
    for table in ("uploaded_dmr", "fetched_analog"):  # a repeater's own coordinates, when its list has them
        _add_column(conn, table, "lat", "REAL")
        _add_column(conn, table, "lon", "REAL")
    # RepeaterBook's data belongs to the account whose token downloaded it, and its limits count per account:
    # the app is approved as a distributed client, each user with their own token, and "No redistribution".
    for table in ("fetched_analog", "fetched_digital"):
        _add_column(conn, table, "added_by", "INTEGER")
    _add_column(conn, "repeaterbook_requests", "user_id", "INTEGER")
    if run_once(conn, "repeaterbook-data-belongs-to-its-downloader"):
        with conn:
            for table in ("fetched_analog", "fetched_digital"):
                conn.execute(f"""UPDATE {table} SET added_by = (
                    SELECT d.user_id FROM downloads d WHERE d.service = 'repeaterbook' AND d.ok = 1
                    AND LOWER(d.state) = LOWER({table}.state) ORDER BY d.at DESC LIMIT 1) WHERE added_by IS NULL""")
            for rowid, state, at in conn.execute("SELECT rowid, state, requested_at FROM repeaterbook_requests "
                                                 "WHERE user_id IS NULL").fetchall():
                who = conn.execute("SELECT user_id FROM downloads WHERE service = 'repeaterbook' AND state = ? "
                                   "ORDER BY ABS(at - ?) LIMIT 1", (state, at)).fetchone()
                conn.execute("UPDATE repeaterbook_requests SET user_id = ? WHERE rowid = ?", (who[0] if who else None, rowid))
    # RepeaterBook's agreement with this app allows at most 24 hours. Do not make this longer.
    # RadioReference's data (rr_freqs) is kept a day, like RepeaterBook's (RadioReference didn't say longer is allowed)
    # RadioReference: a frequency's callsign (ham and GMRS repeaters join the repeater lists), and a trunked system's
    # id and its talkgroups (JSON [[number, name, enc], ...], encrypted ones left out) on its control channels
    _add_column(conn, "rr_freqs", "callsign")
    _add_column(conn, "rr_freqs", "sid", "INTEGER")
    _add_column(conn, "rr_freqs", "talkgroups")
    for table in ("fetched_analog", "fetched_digital", "rr_freqs"):
        old = "imported_at <= datetime('now', '-24 hours')"
        _write_if(conn, table, old, f"DELETE FROM {table} WHERE {old}")
    conn.commit()
    # DVRef's talkgroups sit in {"data": {"network": {"talkgroups": ...}}}, which the first reader missed: read the
    # answers already saved again, once, so they need not be asked for again.
    if run_once(conn, "dvref-reread-nested-talkgroups"):
        reread_dvref(conn)
    # The first page with TGIF and SystemX tabs saved a blank prefix for a tab that was never opened, which then
    # dialled that network's talkgroups without their prefix: forget those blanks, once, so the default applies.
    if run_once(conn, "forget-unshown-blank-network-prefixes"):
        forget_blank_network_prefixes(conn)
    return conn


def forget_blank_network_prefixes(conn: sqlite3.Connection) -> int:
    """Drop blank network prefixes from every account's saved selections; returns how many."""
    dropped = 0
    rows = conn.execute("SELECT user_id, value FROM user_settings WHERE name = 'selections'").fetchall()
    for uid, value in rows:
        try:
            saved = json.loads(value)
        except ValueError:
            continue
        prefixes = saved.get("network_prefix") if isinstance(saved, dict) else None
        if not isinstance(prefixes, dict):
            continue
        blanks = [net for net, p in prefixes.items() if p == ""]
        for net in blanks:
            del prefixes[net]
        if blanks:
            dropped += len(blanks)
            with conn:
                conn.execute("UPDATE user_settings SET value = ? WHERE user_id = ? AND name = 'selections'",
                             (json.dumps(saved), uid))
    return dropped


# ---------------------------------------------------------------------------
# Write
# ---------------------------------------------------------------------------

def insert_repeater(
    conn: sqlite3.Connection,
    *,
    source: str,
    callsign: str = "",
    city: str = "",
    state: str = "",
    country: str = "United States",
    rx_freq: float,
    tx_freq: float,
    ctcss_encode: Optional[str] = None,
    mode: str = "FM",
    notes: str = "",
) -> bool:
    """Insert a repeater; silently skip duplicates. Returns True if inserted."""
    try:
        conn.execute(
            """INSERT OR IGNORE INTO repeaters
               (source, callsign, city, state, country, rx_freq, tx_freq,
                ctcss_encode, mode, notes)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (source, callsign or "", city or "", state or "", country,
             rx_freq, tx_freq, ctcss_encode, mode, notes or ""),
        )
        return conn.total_changes > 0
    except sqlite3.IntegrityError:
        return False


def bulk_insert(conn: sqlite3.Connection, rows: list[dict]) -> int:
    """Insert many rows; return number actually inserted."""
    inserted = 0
    for r in rows:
        if insert_repeater(conn, **r):
            inserted += 1
    conn.commit()
    return inserted


# ---------------------------------------------------------------------------
# Uploaded lists
# ---------------------------------------------------------------------------

REPEATERBOOK_SOURCES = ("upload:repeaterbook", "api:repeaterbook")

# kind -> (table, filter for rows of this list)
UPLOADS = {
    "repeaterbook": ("repeaters", "source = 'upload:repeaterbook'"),
    "radioid":      ("uploaded_dmr", "1 = 1"),
    "repeaterbook_api": ("fetched_analog", "1 = 1"),
    "radioid_contacts": ("contacts", "1 = 1"),
    "nedecn": ("nedecn_repeaters", "1 = 1"),
    "mygmrs": ("gmrs_repeaters", "1 = 1"),
    "radioreference": ("rr_freqs", "1 = 1"),
}
# Lists people can upload. Each row notes who uploaded it; rows a site sent have no one.
# The other lists only ever come from a site.
UPLOADABLE = ("repeaterbook", "radioid", "mygmrs")
# RepeaterBook's data, uploaded or downloaded, is seen only by the account that added it (RepeaterBook's approval:
# a distributed client, each user's own token, no redistribution). Its rows always name that account.
PRIVATE = ("repeaterbook", "repeaterbook_api", "mygmrs",  # myGMRS: each user's own exports
           "radioreference")                                 # RadioReference: each user's own login
ME = object()  # the account of the current request (users.user_id())


def _me(owner=ME):
    if owner is ME:
        from . import users  # (users imports this module)
        return users.user_id()
    return owner


def _private_clause(kind: str) -> str:
    """SQL that keeps only the viewer's rows of a private list (one ? parameter), or "" for a shared one."""
    return " AND added_by IS ?" if kind in PRIVATE else ""
# list -> the download that fills it
DOWNLOADED_BY = {"radioid": "radioid", "repeaterbook_api": "repeaterbook", "radioid_contacts": "radioid_contacts",
                 "nedecn": "nedecn", "radioreference": "radioreference"}
ANYONE = object()  # delete_upload: rows of every account and site


def _owner(kind: str) -> str:
    return "added_by" if kind in UPLOADABLE or kind in PRIVATE else "NULL"


def _area(kind: str) -> str:
    """The column a list is kept in parts by: contacts by area (a state or a continent), the rest by state."""
    return "area" if kind == "radioid_contacts" else "state"


_INSERT_DMR = """INSERT OR {verb} INTO uploaded_dmr
    (callsign, city, state, country, network, rx_freq, tx_freq, color_code, talkgroups, lat, lon, added_by)
    VALUES (:callsign, :city, :state, :country, :network, :rx_freq, :tx_freq, :color_code, :talkgroups, :lat, :lon,
            :added_by)"""


def _dmr_values(rows: list[dict], added_by: int | None = None) -> list[dict]:
    return [{"lat": None, "lon": None, **r, "talkgroups": json.dumps(r["talkgroups"]), "added_by": added_by}
            for r in rows]


def replace_state(conn: sqlite3.Connection, kind: str, state: str, rows: list[dict], owner=ME) -> int:
    """Store a site's complete answer for one state, all or nothing. Returns how many are stored.
    RepeaterBook's answer replaces only the downloading account's rows (owner: the current request's account)."""
    table, _ = UPLOADS[kind]
    if kind in PRIVATE:
        return _replace_repeaterbook(conn, state, rows, _me(owner))
    site = f"{_owner(kind)} IS NULL"  # people's uploads stay; a row the site also sent becomes the site's
    rows = sorted(rows, key=lambda r: len(r.get("talkgroups") or ""))
    with conn:
        conn.execute(f"DELETE FROM {table} WHERE LOWER({_area(kind)}) = LOWER(?) AND {site}", (state,))
        if kind == "radioid":  # its DMR repeaters, and its P25, NXDN and D-STAR ones (rows with a mode)
            other = [r for r in rows if r.get("mode")]
            rows = [r for r in rows if not r.get("mode")]
            conn.execute("DELETE FROM radioid_digital WHERE LOWER(state) = LOWER(?)", (state,))
            conn.executemany(
                """INSERT INTO radioid_digital (callsign, city, state, country, rx_freq, tx_freq, mode, settings, lat, lon)
                   VALUES (:callsign, :city, :state, :country, :rx_freq, :tx_freq, :mode, :settings, :lat, :lon)""",
                [{"lat": None, "lon": None, **r, "settings": json.dumps(r.get("settings") or {})} for r in other])
            conn.executemany(_INSERT_DMR.format(verb="REPLACE"), _dmr_values(rows))
            return (conn.execute(f"SELECT COUNT(*) FROM {table} WHERE LOWER({_area(kind)}) = LOWER(?) AND {site}",
                                 (state,)).fetchone()[0]
                    + conn.execute("SELECT COUNT(*) FROM radioid_digital WHERE LOWER(state) = LOWER(?)",
                                   (state,)).fetchone()[0])
        elif kind == "radioid_contacts":
            conn.executemany(
                """INSERT OR REPLACE INTO contacts (radio_id, callsign, name, city, state, country, area)
                   VALUES (:radio_id, :callsign, :name, :city, :state, :country, :area)""",
                [{**r, "area": state} for r in rows])
        return conn.execute(f"SELECT COUNT(*) FROM {table} WHERE LOWER({_area(kind)}) = LOWER(?) AND {site}",
                            (state,)).fetchone()[0]


def _replace_repeaterbook(conn: sqlite3.Connection, state: str, rows: list[dict], owner: int | None) -> int:
    """RepeaterBook's answer for one state, for one account: its analog repeaters, and its digital ones."""
    analog = [r for r in rows if r.get("mode", "FM") == "FM"]
    digital = [r for r in rows if r.get("mode", "FM") != "FM"]
    mine = "LOWER(state) = LOWER(?) AND added_by IS ?"
    with conn:
        conn.execute(f"DELETE FROM fetched_analog WHERE {mine}", (state, owner))
        conn.execute(f"DELETE FROM fetched_digital WHERE {mine}", (state, owner))
        conn.executemany(
            """INSERT INTO fetched_analog (callsign, city, state, country, rx_freq, tx_freq, ctcss_encode, lat, lon,
                                          details, added_by)
               VALUES (:callsign, :city, :state, :country, :rx_freq, :tx_freq, :ctcss_encode, :lat, :lon, :details,
                       :added_by)""",
            [{"lat": None, "lon": None, **r, "details": json.dumps(r.get("details") or {}), "added_by": owner}
             for r in analog])
        conn.executemany(
            """INSERT INTO fetched_digital (callsign, city, state, country, rx_freq, tx_freq, mode, settings, lat, lon,
                                           details, added_by)
               VALUES (:callsign, :city, :state, :country, :rx_freq, :tx_freq, :mode, :settings, :lat, :lon, :details,
                       :added_by)""",
            [{"lat": None, "lon": None, **r, "settings": json.dumps(r.get("settings") or {}),
              "details": json.dumps(r.get("details") or {}), "added_by": owner} for r in digital])
        return (conn.execute(f"SELECT COUNT(*) FROM fetched_analog WHERE {mine}", (state, owner)).fetchone()[0]
                + conn.execute(f"SELECT COUNT(*) FROM fetched_digital WHERE {mine}", (state, owner)).fetchone()[0])


def save_upload(conn: sqlite3.Connection, kind: str, rows: list[dict], added_by: int | None = None) -> int:
    """
    Add or update one account's repeaters, all or nothing. Returns how many are stored from this list.
    A repeater already saved by a site or by someone else stays as it is: an upload never changes shared rows.
    RepeaterBook uploads are each account's own, so another account's copy of a repeater doesn't stop this one.
    """
    keys = {(r["callsign"], r["rx_freq"], r["state"]) for r in rows}
    table, where = UPLOADS[kind]
    mine = f"{where} AND added_by IS ?"
    # The first of identical rows is kept, so put the most complete rows first.
    rows = sorted(rows, key=lambda r: len(r.get("talkgroups") or r.get("ctcss_encode") or ""), reverse=True)
    with conn:
        conn.executemany(f"DELETE FROM {table} WHERE {mine} AND callsign = ? AND rx_freq = ? AND state = ?",
                         [(added_by, *k) for k in sorted(keys)])
        before = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {mine}", (added_by,)).fetchone()[0]
        if kind == "repeaterbook":
            conn.executemany(
                """INSERT OR IGNORE INTO repeaters
                   (source, callsign, city, state, country, rx_freq, tx_freq, ctcss_encode, mode, notes, added_by)
                   VALUES ('upload:repeaterbook', :callsign, :city, :state, :country, :rx_freq, :tx_freq,
                           :ctcss_encode, 'FM', '', :added_by)""", [{**r, "added_by": added_by} for r in rows])
        else:
            conn.executemany(_INSERT_DMR.format(verb="IGNORE"), _dmr_values(rows, added_by))
        return conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {mine}", (added_by,)).fetchone()[0] - before


def save_gmrs(conn: sqlite3.Connection, state: str, rows: list[dict], owner=ME) -> int:
    """One account's myGMRS export for a state: it replaces what that account had for the state. Returns how many."""
    owner = _me(owner)
    with conn:
        conn.execute("DELETE FROM gmrs_repeaters WHERE added_by IS ? AND LOWER(state) = LOWER(?)", (owner, state))
        conn.executemany(
            """INSERT INTO gmrs_repeaters (added_by, state, mygmrs_id, name, rx_freq, tx_freq, rx_tone, tx_tone,
                                          rx_tone_text, tx_tone_text, status, access, updated, notes, lat, lon)
               VALUES (:added_by, :state, :mygmrs_id, :name, :rx_freq, :tx_freq, :rx_tone, :tx_tone, :rx_tone_text,
                       :tx_tone_text, :status, :access, :updated, :notes, :lat, :lon)""",
            [{**r, "added_by": owner, "state": state} for r in rows])
        return conn.execute("SELECT COUNT(*) FROM gmrs_repeaters WHERE added_by IS ? AND LOWER(state) = LOWER(?)",
                            (owner, state)).fetchone()[0]


def gmrs_in(conn: sqlite3.Connection, states: list[str], owner=ME) -> list[dict]:
    """This account's GMRS repeaters in these states, by state and name."""
    if not states:
        return []
    marks = ",".join("?" * len(states))
    return [dict(r) for r in conn.execute(
        f"SELECT * FROM gmrs_repeaters WHERE added_by IS ? AND LOWER(state) IN ({marks}) ORDER BY state, name, rx_freq",
        (_me(owner), *[s.lower() for s in states]))]


_RR_COLUMNS = ("ctid", "county", "state", "source", "category", "subcategory", "kind", "fid", "rx_freq", "input", "mode",
               "tone", "nac", "ran", "tone_text", "alpha", "descr", "tags", "enc", "color_code", "tg", "slot", "system",
               "updated", "lat", "lon", "callsign", "sid", "talkgroups")


def save_rr(conn: sqlite3.Connection, ctid: int, rows: list[dict], owner=ME) -> int:
    """One account's RadioReference download of a county: it replaces what that account had for the county."""
    owner = _me(owner)
    with conn:
        conn.execute("DELETE FROM rr_freqs WHERE added_by IS ? AND ctid = ?", (owner, ctid))
        conn.executemany(
            f"INSERT INTO rr_freqs (added_by, {', '.join(_RR_COLUMNS)}) "
            f"VALUES (:added_by, {', '.join(':' + c for c in _RR_COLUMNS)})",
            [{**{c: r.get(c) for c in _RR_COLUMNS}, "added_by": owner, "ctid": ctid,
              **{c: r.get(c) or "" for c in ("county", "source", "category", "subcategory", "tone", "nac", "tone_text",
                                              "alpha", "descr", "tags", "color_code", "tg", "slot", "system", "updated",
                                              "callsign", "talkgroups")},
              "enc": int(r.get("enc") or 0), "kind": r.get("kind") or "conv"} for r in rows])
        return conn.execute("SELECT COUNT(*) FROM rr_freqs WHERE added_by IS ? AND ctid = ?", (owner, ctid)).fetchone()[0]


RR_LIST_DAYS = 180   # a stored county or tag list is asked for again after this (the owner: they hardly change)


STRUCTURE_DAYS = 30  # RadioReference's structure answers (a county's lists, an agency's ...) are reused this long


def rr_list(conn: sqlite3.Connection, name: str, days: float = RR_LIST_DAYS) -> tuple[list | None, bool]:
    """A stored RadioReference list and whether it is still fresh (`days`): (None, False) when there is none."""
    row = conn.execute("SELECT value, saved_at FROM rr_lists WHERE name = ?", (name,)).fetchone()
    if not row:
        return None, False
    try:
        value = json.loads(row[0])
    except ValueError:
        return None, False
    return value, time.time() - row[1] < days * 86400


def save_rr_list(conn: sqlite3.Connection, name: str, value) -> None:
    with conn:
        conn.execute("INSERT OR REPLACE INTO rr_lists (name, value, saved_at) VALUES (?, ?, ?)",
                     (name, json.dumps(value, separators=(",", ":")), time.time()))


def rr_in(conn: sqlite3.Connection, states: list[str], owner=ME) -> list[dict]:
    """This account's RadioReference frequencies in these states, by county, source, category and frequency."""
    if not states:
        return []
    marks = ",".join("?" * len(states))
    return [dict(r) for r in conn.execute(
        f"SELECT * FROM rr_freqs WHERE added_by IS ? AND LOWER(state) IN ({marks}) "
        f"ORDER BY state, county, kind, source, category, subcategory, rx_freq", (_me(owner), *[s.lower() for s in states]))]


CUSTOM_MAX = 500  # repeaters an account may add by hand


def _custom_row(r: sqlite3.Row) -> dict:
    out = dict(r)
    try:
        out["settings"] = json.loads(out["settings"] or "{}")
    except ValueError:
        out["settings"] = {}
    return out


def custom_repeaters(conn: sqlite3.Connection, states: list[str] | None = None, modes: tuple = (), owner=ME) -> list[dict]:
    """This account's own repeaters, all or only those in these states and modes, by state, mode and name."""
    sql, params = "SELECT * FROM custom_repeaters WHERE user_id IS ?", [_me(owner)]
    if states is not None:
        sql += f" AND LOWER(state) IN ({','.join('?' * len(states)) or 'NULL'})"
        params += [s.lower() for s in states]
    if modes:
        sql += f" AND mode IN ({','.join('?' * len(modes))})"
        params += list(modes)
    return [_custom_row(r) for r in conn.execute(sql + " ORDER BY state, mode, name, rx_freq", params)]


def save_custom(conn: sqlite3.Connection, row: dict, rid: int | None = None, owner=ME) -> dict | None:
    """Add one of this account's repeaters, or change it (rid); None if rid isn't theirs. ValueError when full."""
    owner, now = _me(owner), time.time()
    values = {**{k: row.get(k, "") for k in ("mode", "name", "callsign", "city", "state")},
              "rx_freq": row["rx_freq"], "tx_freq": row["tx_freq"], "settings": json.dumps(row.get("settings") or {}),
              "user_id": owner, "now": now, "id": rid}
    with conn:
        if rid is None:
            if conn.execute("SELECT COUNT(*) FROM custom_repeaters WHERE user_id IS ?", (owner,)).fetchone()[0] >= CUSTOM_MAX:
                raise ValueError(f"You have {CUSTOM_MAX} repeaters of your own, the most an account can keep. "
                                 "Delete some first.")
            rid = conn.execute(
                """INSERT INTO custom_repeaters (user_id, mode, name, callsign, city, state, rx_freq, tx_freq, settings,
                                                 created_at, updated_at)
                   VALUES (:user_id, :mode, :name, :callsign, :city, :state, :rx_freq, :tx_freq, :settings, :now, :now)""",
                values).lastrowid
        elif not conn.execute(
                """UPDATE custom_repeaters SET mode = :mode, name = :name, callsign = :callsign, city = :city,
                   state = :state, rx_freq = :rx_freq, tx_freq = :tx_freq, settings = :settings, updated_at = :now
                   WHERE id = :id AND user_id IS :user_id""", values).rowcount:
            return None
    return _custom_row(conn.execute("SELECT * FROM custom_repeaters WHERE id = ?", (rid,)).fetchone())


def delete_custom(conn: sqlite3.Connection, rid: int, owner=ME) -> bool:
    with conn:
        return conn.execute("DELETE FROM custom_repeaters WHERE id = ? AND user_id IS ?", (rid, _me(owner))).rowcount > 0


DAY = 24 * 3600


def repeaterbook_limits(conn: sqlite3.Connection, state: str, now: float, owner=ME) -> tuple[float, int, bool]:
    """Return (paused until, this account's requests in the last 24 hours, whether one of them was for this state).
    The limits count per account and token; a pause RepeaterBook asks for holds for everyone (one server)."""
    pause = conn.execute("SELECT until FROM repeaterbook_pause").fetchone()
    # requests from before the limits were per account, whose account isn't known, count for everyone
    recent = [r[0] for r in conn.execute("SELECT state FROM repeaterbook_requests WHERE requested_at > ? "
                                         "AND (user_id IS ? OR user_id IS NULL)", (now - DAY, _me(owner)))]
    return (pause[0] if pause else 0.0), len(recent), state in recent


def log_repeaterbook_request(conn: sqlite3.Connection, state: str, now: float, owner=ME) -> None:
    with conn:
        conn.execute("DELETE FROM repeaterbook_requests WHERE requested_at <= ?", (now - DAY,))
        conn.execute("INSERT INTO repeaterbook_requests (requested_at, state, user_id) VALUES (?, ?, ?)",
                     (now, state, _me(owner)))


def forget_repeaterbook_request(conn: sqlite3.Connection, state: str, at: float) -> None:
    with conn:
        conn.execute("DELETE FROM repeaterbook_requests WHERE state = ? AND requested_at = ?", (state, at))


def pause_site(conn: sqlite3.Connection, site: str, until: float) -> None:
    with conn:
        conn.execute("INSERT OR REPLACE INTO site_pause (site, until) VALUES (?, ?)", (site, until))


def site_paused_until(conn: sqlite3.Connection, site: str) -> float:
    if site == "repeaterbook":
        row = conn.execute("SELECT until FROM repeaterbook_pause").fetchone()
    else:
        row = conn.execute("SELECT until FROM site_pause WHERE site = ?", (site,)).fetchone()
    return row[0] if row else 0.0


def pause_repeaterbook(conn: sqlite3.Connection, until: float) -> None:
    with conn:
        conn.execute("INSERT OR REPLACE INTO repeaterbook_pause VALUES (1, ?)", (until,))


STALE_DAYS = 30  # a state's list older than this is shown as out of date; codeplugs can still be made


def _is_stale(updated: str | None, now: float | None = None) -> bool:
    """imported_at is SQLite's datetime('now'): UTC, "YYYY-MM-DD HH:MM:SS"."""
    if not updated:
        return False
    try:
        when = datetime.strptime(updated[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return False
    return (now if now is not None else time.time()) - when > STALE_DAYS * DAY


def _usernames(conn: sqlite3.Connection) -> dict:
    return dict(conn.execute("SELECT id, username FROM users"))


def list_uploads(conn: sqlite3.Connection, now: float | None = None, viewer=ME) -> list[dict]:
    """
    Each saved list, with a row for each state and each account that uploaded to it: how many, when it was
    last updated, if that is out of date, and who added it. Rows a site sent have added_by None, and "by"
    names who last asked for that download.
    """
    names = _usernames(conn)
    out = []
    me = _me(viewer)
    for kind, (table, where) in UPLOADS.items():
        params = (me,) if kind in PRIVATE else ()
        where += _private_clause(kind)    # RepeaterBook's: only the viewer's own
        count, updated = conn.execute(f"SELECT COUNT(*), MAX(imported_at) FROM {table} WHERE {where}", params).fetchone()
        if count:
            per_state = []
            part = _area(kind)
            for state, added_by, n, last in conn.execute(
                    f"SELECT {part}, {_owner(kind)}, COUNT(*), MAX(imported_at) FROM {table} WHERE {where} "
                    f"GROUP BY {part}, {_owner(kind)} ORDER BY {part}, {_owner(kind)} IS NOT NULL, {_owner(kind)}",
                    params):
                if added_by is not None:
                    by = names.get(added_by, "")
                else:
                    asked = last_download(conn, DOWNLOADED_BY.get(kind, ""), "" if kind == "nedecn" else (state or ""))
                    by = asked[1] if asked else ""
                per_state.append({"state": state or "", "count": n, "updated": last, "stale": _is_stale(last, now),
                                  "added_by": added_by, "by": by})
            out.append({"kind": kind, "count": count, "updated": updated,
                        "states": [s["state"] for s in per_state], "per_state": per_state})
    return out


def delete_upload(conn: sqlite3.Connection, kind: str, state: str | None = None, added_by=ANYONE) -> int:
    """
    Delete a saved list, or only one state of it. added_by limits it to one account's uploads,
    or with None to the rows a site sent.
    """
    table, where = UPLOADS[kind]
    params: list = []
    if state is not None:
        where += f" AND COALESCE({_area(kind)}, '') = ?"
        params.append(state)
    if added_by is not ANYONE:
        where += f" AND {_owner(kind)} IS ?"
        params.append(added_by)
    with conn:
        return conn.execute(f"DELETE FROM {table} WHERE {where}", params).rowcount


def log_download(conn: sqlite3.Connection, user_id: int | None, service: str, state: str, ok: bool,
                 now: float | None = None, message: str = "") -> None:
    with conn:
        conn.execute("INSERT INTO downloads (at, user_id, service, state, ok, message) VALUES (?, ?, ?, ?, ?, ?)",
                     (time.time() if now is None else now, user_id, service, state or "", int(ok), message[:2000]))


def last_download(conn: sqlite3.Connection, service: str, state: str = "", user=None) -> tuple[float, str] | None:
    """When a download last saved something, and the name of who asked for it (only this account's, if given)."""
    row = conn.execute("SELECT d.at, COALESCE(u.username, '') FROM downloads d LEFT JOIN users u ON u.id = d.user_id "
                       "WHERE d.service = ? AND d.state = ? AND d.ok = 1"
                       + (" AND d.user_id IS ?" if user is not None else "") + " ORDER BY d.at DESC LIMIT 1",
                       (service, state or "", *(() if user is None else (user,)))).fetchone()
    return (row[0], row[1]) if row else None


def saved_since(conn: sqlite3.Connection, service: str, kind: str, state: str) -> float | None:
    """When a site's rows for this state were last saved, if any are still saved; None otherwise."""
    last = last_download(conn, service, state)
    if not last:
        return None
    table, where = UPLOADS[kind]
    count = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {where} AND COALESCE({_area(kind)}, '') = ? "
                         f"AND {_owner(kind)} IS NULL", (state or "",)).fetchone()[0]
    return last[0] if count else None


def last_attempt(conn: sqlite3.Connection, service: str) -> float:
    """When a download was last tried, whether it saved anything or not."""
    row = conn.execute("SELECT MAX(at) FROM downloads WHERE service = ?", (service,)).fetchone()
    return row[0] or 0.0


def run_once(conn: sqlite3.Connection, name: str) -> bool:
    """True the first time it is asked about this name, so an upgrade step runs only once."""
    if conn.execute("SELECT 1 FROM migrations WHERE name = ?", (name,)).fetchone():
        return False     # already run: no write (every request asks)
    with conn:
        return conn.execute("INSERT OR IGNORE INTO migrations VALUES (?)", (name,)).rowcount == 1


def saved_contacts(conn: sqlite3.Connection, states: list[str], continents: list[str] = ()) -> list[dict]:
    """
    Saved people who live in these states, or in a country on these continents, whichever
    download brought them. Sorted by callsign.
    """
    if continents:
        wanted = set(continents)
        names = {s.lower() for s in states}
        rows = [dict(r) for r in conn.execute("SELECT * FROM contacts ORDER BY callsign, radio_id")]
        return [r for r in rows if (r["state"] or "").lower() in names or continent_of(r["country"] or "") in wanted]
    marks = ",".join("?" * len(states))
    return [dict(r) for r in conn.execute(
        f"SELECT * FROM contacts WHERE LOWER(state) IN ({marks}) ORDER BY callsign, radio_id",
        [s.lower() for s in states])]


def contacts_by_continent(conn: sqlite3.Connection) -> dict[str, int]:
    """How many saved people live on each continent (and "" for countries not matched to one)."""
    out: dict[str, int] = {}
    for country, n in conn.execute("SELECT COALESCE(country, ''), COUNT(*) FROM contacts GROUP BY 1"):
        k = continent_of(country)
        out[k] = out.get(k, 0) + n
    return out


def find_own_id(conn: sqlite3.Connection, radio_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM own_ids WHERE radio_id = ?", (radio_id,)).fetchone()
    return dict(row) if row else None


def save_own_id(conn: sqlite3.Connection, person: dict) -> None:
    with conn:
        conn.execute("INSERT OR REPLACE INTO own_ids VALUES (:radio_id, :callsign, :name, :city, :state)", person)


def find_own_nxdn(conn: sqlite3.Connection, callsign: str) -> list[int] | None:
    """The NXDN IDs found for this call sign before, or None if it wasn't searched."""
    row = conn.execute("SELECT nxdn_ids FROM own_nxdn WHERE callsign = ?", (callsign.strip().upper(),)).fetchone()
    return json.loads(row[0]) if row else None


def save_own_nxdn(conn: sqlite3.Connection, callsign: str, nxdn_ids: list[int]) -> None:
    with conn:
        conn.execute("INSERT OR REPLACE INTO own_nxdn VALUES (?, ?, ?)",
                     (callsign.strip().upper(), json.dumps(list(nxdn_ids)), time.time()))


def get_settings(conn: sqlite3.Connection) -> dict:
    return {name: json.loads(value) for name, value in conn.execute("SELECT name, value FROM settings")}


def save_settings(conn: sqlite3.Connection, values: dict) -> None:
    with conn:
        conn.executemany("INSERT OR REPLACE INTO settings VALUES (?, ?)", [(k, json.dumps(v)) for k, v in values.items()])


def replace_nedecn(conn: sqlite3.Connection, rows: list[dict]) -> int:
    """Store NEDECN's whole list, all or nothing."""
    with conn:
        conn.execute("DELETE FROM nedecn_repeaters")
        conn.executemany(
            """INSERT INTO nedecn_repeaters (callsign, city, state, rx_freq, tx_freq, color_code, lat, lon, talkgroups, page)
               VALUES (:callsign, :city, :state, :rx_freq, :tx_freq, :color_code, :lat, :lon, :talkgroups, :page)""",
            [{**r, "talkgroups": json.dumps(r["talkgroups"])} for r in rows])
        return conn.execute("SELECT COUNT(*) FROM nedecn_repeaters").fetchone()[0]


def dvref_round(conn: sqlite3.Connection, now: float | None = None) -> set[str]:
    """Slugs whose talkgroups were saved in the current round of DVRef attempts; a round lasts a day."""
    row = conn.execute("SELECT value FROM dvref_data WHERE name = 'round'").fetchone()
    found = json.loads(row[0]) if row else {}
    if not found or (time.time() if now is None else now) - found.get("started", 0) > DAY:
        return set()
    return set(found.get("done", []))


def merge_dvref(conn: sqlite3.Connection, result: dict, now: float | None = None) -> tuple[int, int]:
    """
    Store one DVRef attempt: the network and reflector lists are replaced; talkgroups are replaced only for the
    networks fetched now, and dropped for networks DVRef no longer lists. Returns (networks, talkgroups) saved.
    """
    from .dvref import network_key
    now = time.time() if now is None else now
    done = dvref_round(conn, now)
    row = conn.execute("SELECT value FROM dvref_data WHERE name = 'round'").fetchone()
    started = json.loads(row[0]).get("started", now) if row and done else now
    listed = {n["name"] for n in result["networks"]}
    with conn:
        for name in {r[0] for r in conn.execute("SELECT DISTINCT network FROM dvref_talkgroups")} - listed:
            conn.execute("DELETE FROM dvref_talkgroups WHERE network = ?", (name,))
        for n in result["networks"]:
            if n["talkgroups"] is None:
                continue
            conn.execute("DELETE FROM dvref_talkgroups WHERE network = ?", (n["name"],))
            conn.executemany("INSERT INTO dvref_talkgroups (network_key, network, tg, name) VALUES (?, ?, ?, ?)",
                             [(network_key(n["name"]), n["name"], number, name) for number, name in n["talkgroups"]])
            if n["slug"]:
                done.add(n["slug"])
        conn.executemany("INSERT OR REPLACE INTO dvref_data (name, value) VALUES (?, ?)", [
            ("networks", json.dumps([{k: v for k, v in n.items() if k != "talkgroups"} for n in result["networks"]])),
            ("reflectors", json.dumps(result["reflectors"])),
            *([("urfd", json.dumps(result["urfd"]))] if result.get("urfd") is not None else []),  # kept if not sent
            ("raw", json.dumps(result["raw"])),
            ("round", json.dumps({"started": started, "done": sorted(done)}))])
    found = conn.execute("SELECT COUNT(DISTINCT network), COUNT(*) FROM dvref_talkgroups").fetchone()
    return found[0], found[1]


def reread_dvref(conn: sqlite3.Connection) -> int:
    """Read DVRef's saved answers again, after a fix to the reader. Sends nothing. Returns the talkgroups saved."""
    from . import dvref
    found = {r[0]: json.loads(r[1]) for r in conn.execute("SELECT name, value FROM dvref_data")}
    if not found.get("networks") or not found.get("raw"):
        return 0
    networks = dvref.read_saved(found["networks"], found["raw"])
    started = found.get("round", {}).get("started", time.time())
    merge_dvref(conn, {"networks": networks, "reflectors": found.get("reflectors", {}), "raw": found["raw"]},
                now=started)  # the round keeps its start
    return conn.execute("SELECT COUNT(*) FROM dvref_talkgroups").fetchone()[0]


def dmr_networks_in_use(conn: sqlite3.Connection) -> set[str]:
    """Networks of the DMR repeaters saved here, uploaded or downloaded."""
    return {r[0] for r in conn.execute("SELECT DISTINCT network FROM uploaded_dmr WHERE COALESCE(network, '') != ''")}


def save_dvref_unread(conn: sqlite3.Connection, raw: dict) -> None:
    """DVRef's answers from a download this app could not read, kept apart from the last good download."""
    with conn:
        conn.execute("INSERT OR REPLACE INTO dvref_data (name, value) VALUES ('unread', ?)", (json.dumps(raw),))


def dvref_names(conn: sqlite3.Connection) -> dict[str, dict[int, str]]:
    """{network_key: {talkgroup: name}} from the last DVRef download; the first name for a number wins."""
    out: dict[str, dict[int, str]] = {}
    for key, tg, name in conn.execute("SELECT network_key, tg, name FROM dvref_talkgroups ORDER BY rowid"):
        out.setdefault(key, {}).setdefault(tg, name)
    return out


def dvref_urfd(conn: sqlite3.Connection) -> list:
    """DVRef's URFD reflectors as it sent them (a reference list)."""
    row = conn.execute("SELECT value FROM dvref_data WHERE name = 'urfd'").fetchone()
    return json.loads(row[0]) if row else []


def dvref_reflectors(conn: sqlite3.Connection) -> dict[str, list]:
    row = conn.execute("SELECT value FROM dvref_data WHERE name = 'reflectors'").fetchone()
    return json.loads(row[0]) if row else {}


def analog_kept(conn: sqlite3.Connection, states: list[str], now: float | None = None, owner=ME) -> dict:
    """
    For each state, when its RepeaterBook analog repeaters are deleted (24 hours after they were downloaded), or
    when they were: {"until": {state: time}, "expired": {state: time}}, seconds since 1970. A state never
    downloaded is in neither.
    """
    now = time.time() if now is None else now
    me = _me(owner)
    until, expired = {}, {}
    for state in dict.fromkeys(states):
        row = conn.execute("SELECT MIN(strftime('%s', imported_at)) FROM fetched_analog WHERE LOWER(state) = LOWER(?) "
                           "AND added_by IS ?", (state, me)).fetchone()
        if row and row[0]:
            until[state] = float(row[0]) + DAY
            continue
        last = last_download(conn, "repeaterbook", state, user=me)
        if last and last[0] + DAY <= now:  # downloaded, and deleted since; not one that simply had none
            expired[state] = last[0] + DAY
    return {"until": until, "expired": expired}


def save_network_list(conn: sqlite3.Connection, name: str, value, now: float | None = None) -> None:
    with conn:
        conn.execute("INSERT OR REPLACE INTO network_lists (name, value, saved_at) VALUES (?, ?, ?)",
                     (name, json.dumps(value), time.time() if now is None else now))


def network_list(conn: sqlite3.Connection, name: str, default=None):
    """A saved list and when it was saved, or (default, None)."""
    row = conn.execute("SELECT value, saved_at FROM network_lists WHERE name = ?", (name,)).fetchone()
    return (json.loads(row[0]), row[1]) if row else (default, None)


def nedecn_age(conn: sqlite3.Connection) -> float | None:
    """Seconds since NEDECN's list was downloaded, or None if it never was."""
    row = conn.execute("SELECT (julianday('now') - julianday(MAX(imported_at))) * 86400 FROM nedecn_repeaters").fetchone()
    return row[0]


def nedecn_in(conn: sqlite3.Connection, state: str) -> list[dict]:
    rows = conn.execute("SELECT * FROM nedecn_repeaters WHERE LOWER(state) = LOWER(?)", (state,)).fetchall()
    return [{**dict(r), "talkgroups": json.loads(r["talkgroups"])} for r in rows]


def fetched_digital_in(conn: sqlite3.Connection, state: str, mode: str | None = None, owner=ME) -> list[dict]:
    """RepeaterBook's digital repeaters for a state that this account downloaded (deleted after 24 hours)."""
    rows = conn.execute("SELECT * FROM fetched_digital WHERE LOWER(state) = LOWER(?) AND added_by IS ?"
                        + (" AND mode = ?" if mode else "") + " ORDER BY city, rx_freq",
                        (state, _me(owner), mode) if mode else (state, _me(owner))).fetchall()
    return [{**dict(r), "settings": json.loads(r["settings"] or "{}"), "details": _details(r)} for r in rows]


def _details(row: sqlite3.Row) -> dict:
    try:
        return json.loads(row["details"] or "{}") if "details" in row.keys() else {}
    except ValueError:
        return {}


def radioid_digital_in(conn: sqlite3.Connection, state: str) -> list[dict]:
    """RadioID's P25, NXDN and D-STAR repeaters for a state."""
    rows = conn.execute("SELECT * FROM radioid_digital WHERE LOWER(state) = LOWER(?) ORDER BY city, rx_freq",
                        (state,)).fetchall()
    return [{**dict(r), "settings": json.loads(r["settings"] or "{}"), "details": {}} for r in rows]


def save_site_fields(conn: sqlite3.Connection, site: str, fields) -> None:
    with conn:
        conn.execute("INSERT OR REPLACE INTO site_fields VALUES (?, ?, ?)", (site, json.dumps(sorted(fields)), time.time()))


def search_uploaded_dmr(conn: sqlite3.Connection, state: str) -> list[Repeater]:
    rows = conn.execute(
        "SELECT * FROM uploaded_dmr WHERE LOWER(state) = LOWER(?) ORDER BY city, rx_freq", (state,)).fetchall()
    return [Repeater(
        callsign=r["callsign"], city=r["city"], state=r["state"], country=r["country"], rx_freq=r["rx_freq"],
        offset=round(r["tx_freq"] - r["rx_freq"], 5), color_code=r["color_code"],
        network=r["network"] or "Not listed",
        status="on-air", talkgroups=[Talkgroup(tg, slot, name) for slot, tg, name in json.loads(r["talkgroups"])],
        lat=r["lat"], lon=r["lon"],
    ) for r in rows]


# ---------------------------------------------------------------------------
# Read
# ---------------------------------------------------------------------------

@dataclass
class RepeaterRecord:
    id:           int
    source:       str
    callsign:     str
    city:         str
    state:        str
    country:      str
    rx_freq:      float
    tx_freq:      float
    ctcss_encode: Optional[str]
    mode:         str
    notes:        str
    lat:          Optional[float] = None
    lon:          Optional[float] = None
    details:      dict = field(default_factory=dict)  # RepeaterBook's (see user_lists.repeaterbook_details)


def _row_to_record(row: sqlite3.Row) -> RepeaterRecord:
    return RepeaterRecord(
        id           = row["id"],
        source       = row["source"],
        callsign     = row["callsign"],
        city         = row["city"],
        state        = row["state"],
        country      = row["country"],
        rx_freq      = row["rx_freq"],
        tx_freq      = row["tx_freq"],
        ctcss_encode = row["ctcss_encode"],
        mode         = row["mode"],
        notes        = row["notes"],
        lat          = row["lat"] if "lat" in row.keys() else None,
        lon          = row["lon"] if "lon" in row.keys() else None,
        details      = _details(row),
    )


def search_analog(
    conn: sqlite3.Connection,
    *,
    state: Optional[str] = None,
    city: Optional[str] = None,
    min_freq: float = 144.0,
    max_freq: float = 450.0,
    owner=ME,
) -> list[RepeaterRecord]:
    """Return FM repeaters matching state/city, in 2m/70cm bands only."""
    clauses = [
        "mode = 'FM'",
        "rx_freq >= ?",
        "rx_freq <= ?",
        "NOT (rx_freq >= 148 AND rx_freq < 420)",  # exclude 222 MHz band
    ]
    params: list = [min_freq, max_freq]

    if state:
        clauses.append("LOWER(state) = LOWER(?)")
        params.append(state)
    if city:
        clauses.append("LOWER(city) LIKE LOWER(?)")
        params.append(f"%{city}%")

    rows = []
    me = _me(owner)
    # newest source first: callers keep the first of duplicates. RepeaterBook's rows only for the account that added
    # them; other lists in the repeaters table (PDF imports) are everyone's.
    for table, mine in (("fetched_analog", "added_by IS ?"),
                        ("repeaters", "(source != 'upload:repeaterbook' OR added_by IS ?)")):
        sql = f"SELECT * FROM {table} WHERE {' AND '.join(clauses)} AND {mine} ORDER BY state, city, rx_freq"
        rows += conn.execute(sql, [*params, me]).fetchall()
    return [_row_to_record(r) for r in rows]


def get_stats(conn: sqlite3.Connection) -> dict:
    rows = conn.execute(
        "SELECT mode, COUNT(*) as cnt FROM repeaters GROUP BY mode ORDER BY cnt DESC"
    ).fetchall()
    total = conn.execute("SELECT COUNT(*) FROM repeaters").fetchone()[0]
    states = conn.execute(
        "SELECT COUNT(DISTINCT state) FROM repeaters WHERE state != ''"
    ).fetchone()[0]
    sources = conn.execute(
        "SELECT COUNT(DISTINCT source) FROM repeaters"
    ).fetchone()[0]
    return {
        "total": total,
        "states": states,
        "sources": sources,
        "by_mode": {r["mode"]: r["cnt"] for r in rows},
    }


def list_states(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT DISTINCT state FROM repeaters WHERE state != '' ORDER BY state"
    ).fetchall()
    return [r["state"] for r in rows]
