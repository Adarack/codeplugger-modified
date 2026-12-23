"""
The people who use this app.

CODEPLUGGER_AUTH chooses how they sign in. "none", the default, is the single-user app this has
always been: every request belongs to one owner account, which holds the settings and keys that
earlier versions kept for the whole app. Later sign-in modes add more accounts.

Repeater lists are shared by everyone. Settings and API keys belong to one account.
"""
import contextvars
import json
import os
import sqlite3

from . import repeater_db

MODES = ("none",)
OWNER_NAME = "owner"  # the account made from a single-user install; it can be renamed later

# The account of the request being answered. Set for each request by the web app; code that runs
# outside a request (the CLI, tests) falls back to the owner.
current: contextvars.ContextVar[int | None] = contextvars.ContextVar("codeplugger_user", default=None)


def mode() -> str:
    value = (os.environ.get("CODEPLUGGER_AUTH") or "none").strip().lower()
    if value not in MODES:
        raise RuntimeError(f"CODEPLUGGER_AUTH={value!r} is not supported yet. Use one of: {', '.join(MODES)}.")
    return value


def owner_id(conn: sqlite3.Connection) -> int:
    """The first admin. Made on first use from what a single-user install saved."""
    row = conn.execute("SELECT id FROM users WHERE is_admin = 1 AND disabled = 0 ORDER BY id LIMIT 1").fetchone()
    if row:
        _claim_old_uploads(conn, row[0])
        return row[0]
    with conn:
        if conn.execute("SELECT 1 FROM users LIMIT 1").fetchone() is None:
            uid = conn.execute("INSERT INTO users (username, is_admin, source) VALUES (?, 1, 'local')",
                               (OWNER_NAME,)).lastrowid
            # Settings the app kept for everyone become the owner's. The old table is left as it was.
            conn.execute("INSERT OR IGNORE INTO user_settings (user_id, name, value) "
                         "SELECT ?, name, value FROM settings", (uid,))
        else:  # accounts exist but none is an active admin: should not happen, but never lock the app
            uid = conn.execute("SELECT id FROM users ORDER BY id LIMIT 1").fetchone()[0]
            conn.execute("UPDATE users SET is_admin = 1, disabled = 0 WHERE id = ?", (uid,))
    from . import keys  # keys imports this module
    keys.migrate_file(conn, uid)
    _claim_old_uploads(conn, uid)
    return uid


def _claim_old_uploads(conn: sqlite3.Connection, uid: int) -> None:
    """
    RepeaterBook CSVs uploaded before accounts become the owner's. RadioID rows from then stay the site's:
    uploads and downloads shared one table, so which was which is not known, and only an admin can delete them.
    """
    if repeater_db.run_once(conn, "owner-owns-old-repeaterbook-uploads"):
        with conn:
            conn.execute("UPDATE repeaters SET added_by = ? WHERE source = 'upload:repeaterbook' AND added_by IS NULL",
                         (uid,))


def user_id() -> int:
    """The account the current request belongs to."""
    uid = current.get()
    if uid is not None:
        return uid
    conn = repeater_db.get_connection()
    try:
        return owner_id(conn)
    finally:
        conn.close()


def for_request(scope: dict) -> int:
    """Which account a request belongs to. With sign-in turned off, the owner's."""
    mode()
    return user_id()


def is_admin(uid: int) -> bool:
    conn = repeater_db.get_connection()
    try:
        me = get(conn, uid)
    finally:
        conn.close()
    return bool(me and me["is_admin"] and not me["disabled"])


def get(conn: sqlite3.Connection, uid: int) -> dict | None:
    row = conn.execute("SELECT id, username, email, is_admin, disabled, source FROM users WHERE id = ?", (uid,)).fetchone()
    return dict(row) if row else None


def get_settings(conn: sqlite3.Connection, uid: int) -> dict:
    return {name: json.loads(value) for name, value in
            conn.execute("SELECT name, value FROM user_settings WHERE user_id = ?", (uid,))}


def save_settings(conn: sqlite3.Connection, uid: int, values: dict) -> None:
    with conn:
        conn.executemany("INSERT OR REPLACE INTO user_settings (user_id, name, value) VALUES (?, ?, ?)",
                         [(uid, k, json.dumps(v)) for k, v in values.items()])
