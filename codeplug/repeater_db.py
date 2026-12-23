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
from dataclasses import dataclass
from typing import Optional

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

CREATE UNIQUE INDEX IF NOT EXISTS idx_repeater_key
    ON repeaters(rx_freq, tx_freq, COALESCE(callsign,''), COALESCE(state,''));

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
CREATE TABLE IF NOT EXISTS user_settings (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name    TEXT    NOT NULL,
    value   TEXT    NOT NULL,
    PRIMARY KEY (user_id, name)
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

-- RepeaterBook request limits. Stored so that a restart does not reset them.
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
"""


def _add_column(conn: sqlite3.Connection, table: str, column: str, kind: str = "TEXT DEFAULT ''") -> None:
    """Upgrade a database made by an earlier version."""
    if column not in {c["name"] for c in conn.execute(f"PRAGMA table_info({table})")}:
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
        except sqlite3.OperationalError as e:  # another request added it first
            if "duplicate column" not in str(e):
                raise


def get_connection(db_path: pathlib.Path = DB_PATH) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)  # every statement is IF NOT EXISTS
    _add_column(conn, "uploaded_dmr", "network")
    _add_column(conn, "repeaterbook_requests", "state")
    for table in ("uploaded_dmr", "fetched_analog"):  # a repeater's own coordinates, when its list has them
        _add_column(conn, table, "lat", "REAL")
        _add_column(conn, table, "lon", "REAL")
    # RepeaterBook's agreement with this app allows at most 24 hours. Do not make this longer.
    conn.execute("DELETE FROM fetched_analog WHERE imported_at <= datetime('now', '-24 hours')")
    conn.commit()
    return conn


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

# kind -> (table, filter for rows that came from an upload)
UPLOADS = {
    "repeaterbook": ("repeaters", "source = 'upload:repeaterbook'"),
    "radioid":      ("uploaded_dmr", "1 = 1"),
    "repeaterbook_api": ("fetched_analog", "1 = 1"),
    "radioid_contacts": ("contacts", "1 = 1"),
    "nedecn": ("nedecn_repeaters", "1 = 1"),
}

_INSERT_DMR = """INSERT OR REPLACE INTO uploaded_dmr
    (callsign, city, state, country, network, rx_freq, tx_freq, color_code, talkgroups, lat, lon)
    VALUES (:callsign, :city, :state, :country, :network, :rx_freq, :tx_freq, :color_code, :talkgroups, :lat, :lon)"""


def _dmr_values(rows: list[dict]) -> list[dict]:
    return [{"lat": None, "lon": None, **r, "talkgroups": json.dumps(r["talkgroups"])} for r in rows]


def replace_state(conn: sqlite3.Connection, kind: str, state: str, rows: list[dict]) -> int:
    """Store a site's complete answer for one state, all or nothing. Returns how many are stored."""
    table, _ = UPLOADS[kind]
    rows = sorted(rows, key=lambda r: len(r.get("talkgroups") or ""))
    with conn:
        conn.execute(f"DELETE FROM {table} WHERE LOWER(state) = LOWER(?)", (state,))
        if kind == "radioid":
            conn.executemany(_INSERT_DMR, _dmr_values(rows))
        elif kind == "radioid_contacts":
            conn.executemany(
                """INSERT OR REPLACE INTO contacts (radio_id, callsign, name, city, state, country)
                   VALUES (:radio_id, :callsign, :name, :city, :state, :country)""", rows)
        else:
            conn.executemany(
                """INSERT INTO fetched_analog (callsign, city, state, country, rx_freq, tx_freq, ctcss_encode, lat, lon)
                   VALUES (:callsign, :city, :state, :country, :rx_freq, :tx_freq, :ctcss_encode, :lat, :lon)""",
                [{"lat": None, "lon": None, **r} for r in rows])
        return conn.execute(f"SELECT COUNT(*) FROM {table} WHERE LOWER(state) = LOWER(?)", (state,)).fetchone()[0]


def save_upload(conn: sqlite3.Connection, kind: str, rows: list[dict]) -> int:
    """Add or update repeaters, all or nothing. Returns how many are stored from this list."""
    keys = {(r["callsign"], r["rx_freq"], r["state"]) for r in rows}
    table, where = UPLOADS[kind]
    # A later row replaces an identical site, so put the most complete rows last.
    rows = sorted(rows, key=lambda r: len(r.get("talkgroups") or r.get("ctcss_encode") or ""))
    with conn:
        conn.executemany(
            f"DELETE FROM {table} WHERE {where} AND callsign = ? AND rx_freq = ? AND state = ?", sorted(keys))
        before = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}").fetchone()[0]
        if kind == "repeaterbook":
            conn.executemany(
                """INSERT OR REPLACE INTO repeaters
                   (source, callsign, city, state, country, rx_freq, tx_freq, ctcss_encode, mode, notes)
                   VALUES ('upload:repeaterbook', :callsign, :city, :state, :country, :rx_freq, :tx_freq,
                           :ctcss_encode, 'FM', '')""", rows)
        else:
            conn.executemany(_INSERT_DMR, _dmr_values(rows))
        return conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}").fetchone()[0] - before


DAY = 24 * 3600


def repeaterbook_limits(conn: sqlite3.Connection, state: str, now: float) -> tuple[float, int, bool]:
    """Return (paused until, requests in the last 24 hours, whether one of them was for this state)."""
    pause = conn.execute("SELECT until FROM repeaterbook_pause").fetchone()
    recent = [r[0] for r in conn.execute("SELECT state FROM repeaterbook_requests WHERE requested_at > ?", (now - DAY,))]
    return (pause[0] if pause else 0.0), len(recent), state in recent


def log_repeaterbook_request(conn: sqlite3.Connection, state: str, now: float) -> None:
    with conn:
        conn.execute("DELETE FROM repeaterbook_requests WHERE requested_at <= ?", (now - DAY,))
        conn.execute("INSERT INTO repeaterbook_requests (requested_at, state) VALUES (?, ?)", (now, state))


def forget_repeaterbook_request(conn: sqlite3.Connection, state: str, at: float) -> None:
    with conn:
        conn.execute("DELETE FROM repeaterbook_requests WHERE state = ? AND requested_at = ?", (state, at))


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


def list_uploads(conn: sqlite3.Connection, now: float | None = None) -> list[dict]:
    """Each saved list, with a row for each state: how many, when it was last updated, and if that is out of date."""
    out = []
    for kind, (table, where) in UPLOADS.items():
        count, updated = conn.execute(f"SELECT COUNT(*), MAX(imported_at) FROM {table} WHERE {where}").fetchone()
        if count:
            per_state = [{"state": state or "", "count": n, "updated": last, "stale": _is_stale(last, now)}
                         for state, n, last in conn.execute(
                             f"SELECT state, COUNT(*), MAX(imported_at) FROM {table} WHERE {where} GROUP BY state ORDER BY state")]
            out.append({"kind": kind, "count": count, "updated": updated,
                        "states": [s["state"] for s in per_state], "per_state": per_state})
    return out


def delete_upload(conn: sqlite3.Connection, kind: str, state: str | None = None) -> int:
    """Delete a saved list, or only one state of it."""
    table, where = UPLOADS[kind]
    with conn:
        if state is not None:
            return conn.execute(f"DELETE FROM {table} WHERE {where} AND COALESCE(state, '') = ?", (state,)).rowcount
        return conn.execute(f"DELETE FROM {table} WHERE {where}").rowcount


def saved_contacts(conn: sqlite3.Connection, states: list[str]) -> list[dict]:
    marks = ",".join("?" * len(states))
    return [dict(r) for r in conn.execute(
        f"SELECT * FROM contacts WHERE LOWER(state) IN ({marks}) ORDER BY callsign, radio_id",
        [s.lower() for s in states])]


def find_own_id(conn: sqlite3.Connection, radio_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM own_ids WHERE radio_id = ?", (radio_id,)).fetchone()
    return dict(row) if row else None


def save_own_id(conn: sqlite3.Connection, person: dict) -> None:
    with conn:
        conn.execute("INSERT OR REPLACE INTO own_ids VALUES (:radio_id, :callsign, :name, :city, :state)", person)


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


def nedecn_age(conn: sqlite3.Connection) -> float | None:
    """Seconds since NEDECN's list was downloaded, or None if it never was."""
    row = conn.execute("SELECT (julianday('now') - julianday(MAX(imported_at))) * 86400 FROM nedecn_repeaters").fetchone()
    return row[0]


def nedecn_in(conn: sqlite3.Connection, state: str) -> list[dict]:
    rows = conn.execute("SELECT * FROM nedecn_repeaters WHERE LOWER(state) = LOWER(?)", (state,)).fetchall()
    return [{**dict(r), "talkgroups": json.loads(r["talkgroups"])} for r in rows]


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
    )


def search_analog(
    conn: sqlite3.Connection,
    *,
    state: Optional[str] = None,
    city: Optional[str] = None,
    min_freq: float = 144.0,
    max_freq: float = 450.0,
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
    for table in ("fetched_analog", "repeaters"):  # newest source first: callers keep the first of duplicates
        sql = f"SELECT * FROM {table} WHERE {' AND '.join(clauses)} ORDER BY state, city, rx_freq"
        rows += conn.execute(sql, params).fetchall()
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
