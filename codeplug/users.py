"""
The people who use this app.

CODEPLUGGER_AUTH chooses how they sign in. "none", the default, is the single-user app this has
always been: every request belongs to one owner account, which holds the settings and keys that
earlier versions kept for the whole app. "local" uses the app's own sign-in form (auth.py); admins
add the other accounts. The owner becomes the first admin when one is set up.

Repeater lists are shared by everyone. Settings and API keys belong to one account.
"""
import contextvars
import json
import os
import sqlite3
from http.cookies import CookieError, SimpleCookie

from . import auth, repeater_db

MODES = ("none", "local")
OWNER_NAME = "owner"  # the account made from a single-user install; it can be renamed later
ANONYMOUS = 0         # a request from someone not signed in: no settings, no keys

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
        else:  # accounts exist but none is an active admin, which the rules below prevent: never lock the app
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


def session_token(scope: dict) -> str:
    for name, value in scope.get("headers", []):
        if name == b"cookie":
            try:
                morsel = SimpleCookie(value.decode("latin-1")).get(auth.COOKIE)
            except CookieError:
                continue
            if morsel:
                return morsel.value
    return ""


def for_request(scope: dict) -> int:
    """Which account a request belongs to: with sign-in off, the owner's; otherwise its session's, or ANONYMOUS."""
    if mode() == "none":
        return user_id()
    token = session_token(scope)
    if not token:
        return ANONYMOUS
    conn = repeater_db.get_connection()
    try:
        return auth.session_user(conn, token) or ANONYMOUS
    finally:
        conn.close()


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


# --- Managing accounts ---

class AccountError(ValueError):
    """A change that can't be made; the text says why."""


def accounts(conn: sqlite3.Connection) -> list[dict]:
    return [{**dict(r), "is_admin": bool(r["is_admin"]), "disabled": bool(r["disabled"]),
             "has_password": bool(r["has_password"])} for r in conn.execute(
        "SELECT id, username, COALESCE(email, '') AS email, is_admin, disabled, source, created_at, "
        "password_hash IS NOT NULL AS has_password FROM users ORDER BY username COLLATE NOCASE")]


def needs_setup(conn: sqlite3.Connection) -> bool:
    """True until an active admin can sign in with a password."""
    return conn.execute("SELECT 1 FROM users WHERE is_admin = 1 AND disabled = 0 AND password_hash IS NOT NULL "
                        "LIMIT 1").fetchone() is None


def set_up_first_admin(conn: sqlite3.Connection, username: str, password: str) -> int:
    """
    Give the first admin a name and password. On an install that had no sign-in, that is the owner account,
    so its settings and keys carry over.
    """
    if not needs_setup(conn):
        raise AccountError("An admin is already set up. Sign in instead.")
    _check_new(username, password)
    uid = owner_id(conn)
    if conn.execute("SELECT 1 FROM users WHERE username = ? AND id != ?", (username, uid)).fetchone():
        raise AccountError("That username is taken.")
    with conn:
        conn.execute("UPDATE users SET username = ?, password_hash = ?, is_admin = 1, disabled = 0 WHERE id = ?",
                     (username, auth.hash_password(password), uid))
    return uid


def sign_in(conn: sqlite3.Connection, username: str, password: str) -> int | None:
    row = conn.execute("SELECT id, password_hash, disabled FROM users WHERE username = ?", (username,)).fetchone()
    good = auth.check_password(password, row["password_hash"] if row else None)
    return row["id"] if good and not row["disabled"] else None


def _check_new(username: str, password: str) -> None:
    if problem := auth.username_problem(username) or auth.password_problem(password):
        raise AccountError(problem)


def _active_admins(conn: sqlite3.Connection) -> set[int]:
    return {r[0] for r in conn.execute("SELECT id FROM users WHERE is_admin = 1 AND disabled = 0")}


def create(conn: sqlite3.Connection, username: str, password: str, is_admin: bool = False, email: str = "") -> int:
    _check_new(username, password)
    if conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
        raise AccountError("That username is taken.")
    with conn:
        return conn.execute("INSERT INTO users (username, email, password_hash, is_admin, source) "
                            "VALUES (?, ?, ?, ?, 'local')",
                            (username, email.strip() or None, auth.hash_password(password), int(is_admin))).lastrowid


def update(conn: sqlite3.Connection, uid: int, actor: int, *, is_admin: bool | None = None,
           disabled: bool | None = None, email: str | None = None, password: str | None = None) -> None:
    """An admin's change to an account. Never leaves the app without an active admin."""
    if not get(conn, uid):
        raise AccountError("No such account.")
    admins = _active_admins(conn)
    if uid in admins and (is_admin is False or disabled):
        if uid == actor:
            raise AccountError("You can't remove your own admin rights or disable yourself. Ask another admin.")
        if len(admins) == 1:
            raise AccountError("This is the last admin. Make someone else an admin first.")
    if password is not None and (problem := auth.password_problem(password)):
        raise AccountError(problem)
    with conn:
        if is_admin is not None:
            conn.execute("UPDATE users SET is_admin = ? WHERE id = ?", (int(is_admin), uid))
        if disabled is not None:
            conn.execute("UPDATE users SET disabled = ? WHERE id = ?", (int(disabled), uid))
        if email is not None:
            conn.execute("UPDATE users SET email = ? WHERE id = ?", (email.strip() or None, uid))
        if password is not None:
            conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (auth.hash_password(password), uid))
    if disabled or password is not None:
        auth.end_sessions(conn, uid)  # a disabled account or a reset password signs out everywhere


def delete(conn: sqlite3.Connection, uid: int, actor: int) -> None:
    """Delete an account with its settings, keys and sessions. Its uploads stay; an admin can delete them."""
    if uid == actor:
        raise AccountError("You can't delete your own account. Ask another admin.")
    if not get(conn, uid):
        raise AccountError("No such account.")
    if _active_admins(conn) == {uid}:
        raise AccountError("This is the last admin. Make someone else an admin first.")
    with conn:
        for table in ("sessions", "user_settings", "user_keys"):
            conn.execute(f"DELETE FROM {table} WHERE user_id = ?", (uid,))
        conn.execute("DELETE FROM users WHERE id = ?", (uid,))


def change_own_password(conn: sqlite3.Connection, uid: int, current_password: str, new_password: str,
                        keep_session: str) -> None:
    row = conn.execute("SELECT password_hash FROM users WHERE id = ?", (uid,)).fetchone()
    if not row or not auth.check_password(current_password, row[0]):
        raise AccountError("Your current password is not right.")
    if problem := auth.password_problem(new_password):
        raise AccountError(problem)
    with conn:
        conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (auth.hash_password(new_password), uid))
    auth.end_sessions(conn, uid, keep=keep_session)  # other devices sign in again


def get_settings(conn: sqlite3.Connection, uid: int) -> dict:
    return {name: json.loads(value) for name, value in
            conn.execute("SELECT name, value FROM user_settings WHERE user_id = ?", (uid,))}


def save_settings(conn: sqlite3.Connection, uid: int, values: dict) -> None:
    with conn:
        conn.executemany("INSERT OR REPLACE INTO user_settings (user_id, name, value) VALUES (?, ?, ?)",
                         [(uid, k, json.dumps(v)) for k, v in values.items()])
