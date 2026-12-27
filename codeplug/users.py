"""
The people who use this app.

CODEPLUGGER_AUTH chooses how they sign in. "none", the default, is the single-user app this has
always been: every request belongs to one owner account, which holds the settings and keys that
earlier versions kept for the whole app. "local" uses the app's own sign-in form (auth.py); admins
add the other accounts. The owner becomes the first admin when one is set up.

"proxy" trusts a sign-in done by Authentik in front of the app, through Traefik's forward auth: only
from a trusted proxy address that also sends the shared secret, so nobody reaching the app's port
directly can claim to be someone. Accounts are made on first visit, or linked to an existing account
with the same username or email. "proxy+local" also keeps the app's own form.

Repeater lists are shared by everyone. Settings and API keys belong to one account.
"""
import contextvars
import hmac
import ipaddress
import json
import os
import sqlite3
from dataclasses import dataclass
from http.cookies import CookieError, SimpleCookie

from . import auth, repeater_db

MODES = ("none", "local", "proxy", "proxy+local")
SECRET_HEADER = b"x-codeplugger-proxy-secret"
# Authentik's forward-auth headers, which Traefik copies onto the request (lower case, as ASGI gives them)
_USERNAME, _EMAIL, _UID, _GROUPS = (b"x-authentik-username", b"x-authentik-email", b"x-authentik-uid",
                                    b"x-authentik-groups")
OWNER_NAME = "owner"  # the account made from a single-user install; it can be renamed later
ANONYMOUS = 0         # a request from someone not signed in: no settings, no keys

# The account of the request being answered. Set for each request by the web app; code that runs
# outside a request (the CLI, tests) falls back to the owner.
current: contextvars.ContextVar[int | None] = contextvars.ContextVar("codeplugger_user", default=None)


def mode() -> str:
    value = (os.environ.get("CODEPLUGGER_AUTH") or "none").strip().lower()
    if value not in MODES:
        raise RuntimeError(f"CODEPLUGGER_AUTH={value!r} is not supported. Use one of: {', '.join(MODES)}.")
    if value.startswith("proxy"):
        proxy_settings()  # refuse to start trusting headers with a half-made setup
    return value


def local_sign_in() -> bool:
    return mode() in ("local", "proxy+local")


@dataclass(frozen=True)
class ProxySettings:
    networks: tuple
    secret: str
    admin_group: str
    user_group: str
    logout_url: str


def proxy_settings() -> ProxySettings:
    """The proxy setup, from the environment. Raises RuntimeError when it can't be trusted safely."""
    networks = []
    for part in os.environ.get("CODEPLUGGER_TRUSTED_PROXIES", "").replace(" ", ",").split(","):
        if part:
            try:
                networks.append(ipaddress.ip_network(part, strict=False))
            except ValueError:
                raise RuntimeError(f"CODEPLUGGER_TRUSTED_PROXIES: {part!r} is not an address or network.")
    if not networks:
        raise RuntimeError("CODEPLUGGER_TRUSTED_PROXIES must list the proxy's address, such as 10.10.2.84.")
    secret = os.environ.get("CODEPLUGGER_PROXY_SECRET", "").strip()
    if len(secret) < 24:
        raise RuntimeError("CODEPLUGGER_PROXY_SECRET must be at least 24 characters, and the proxy must send it "
                           "in the X-CodePlugger-Proxy-Secret header.")
    return ProxySettings(tuple(networks), secret,
                         os.environ.get("CODEPLUGGER_ADMIN_GROUP", "codeplugger-admins").strip(),
                         os.environ.get("CODEPLUGGER_USER_GROUP", "").strip(),
                         os.environ.get("CODEPLUGGER_LOGOUT_URL", "").strip())


@dataclass(frozen=True)
class ProxyUser:
    username: str
    email: str
    external_id: str
    groups: frozenset


def _headers(scope) -> dict:
    found: dict = {}
    for name, value in scope.get("headers", []):
        found.setdefault(name, value.decode("utf-8", "replace").strip())
    return found


def proxy_user(scope) -> ProxyUser | None:
    """The person Authentik signed in, if this request came through the trusted proxy with its secret."""
    if not mode().startswith("proxy"):
        return None
    settings = proxy_settings()
    try:
        address = ipaddress.ip_address((scope.get("client") or ("", 0))[0])
    except ValueError:
        return None
    if not any(address in net for net in settings.networks):
        return None
    headers = _headers(scope)
    if not hmac.compare_digest(headers.get(SECRET_HEADER, "").encode(), settings.secret.encode()):
        return None
    username = headers.get(_USERNAME, "")
    if not username or len(username) > 150:
        return None
    groups = frozenset(g.strip() for g in headers.get(_GROUPS, "").split("|") if g.strip())
    return ProxyUser(username, headers.get(_EMAIL, "")[:254], "authentik:" + (headers.get(_UID) or username)[:200],
                     groups)


def _free_username(conn: sqlite3.Connection, wanted: str) -> str:
    base = "".join(c if c.isalnum() or c in "._@-" else "_" for c in wanted).strip("._@-")[:60] or "user"
    name, n = base, 1
    while conn.execute("SELECT 1 FROM users WHERE username = ?", (name,)).fetchone():
        n += 1
        name = f"{base}-{n}"
    return name


def account_for(conn: sqlite3.Connection, person: ProxyUser) -> int | None:
    """
    The account for someone Authentik signed in: the one linked to them, else an unlinked account with the
    same username, else one with the same email, else a new one. None when they may not use the app.
    Members of the admin group become admins; leaving the group doesn't remove it (an admin does).
    """
    settings = proxy_settings()
    admin = bool(settings.admin_group) and settings.admin_group in person.groups
    row = conn.execute("SELECT id, disabled, is_admin FROM users WHERE external_id = ?", (person.external_id,)).fetchone()
    if row is None:
        for column, value in (("username", person.username), ("email", person.email)):
            if value:
                row = conn.execute(f"SELECT id, disabled, is_admin FROM users WHERE {column} = ? "
                                   "AND external_id IS NULL ORDER BY id LIMIT 1", (value,)).fetchone()
                if row:
                    with conn:  # an account without an email takes Authentik's
                        conn.execute("UPDATE users SET external_id = ?, email = COALESCE(email, NULLIF(?, '')) "
                                     "WHERE id = ?", (person.external_id, person.email, row["id"]))
                    break
    if row is None:
        if settings.user_group and settings.user_group not in person.groups and not admin:
            return None
        with conn:
            try:
                return conn.execute(
                    "INSERT INTO users (username, email, is_admin, source, external_id) VALUES (?, ?, ?, 'authentik', ?)",
                    (_free_username(conn, person.username), person.email or None, int(admin),
                     person.external_id)).lastrowid
            except sqlite3.IntegrityError:  # another request made it at the same moment
                row = conn.execute("SELECT id, disabled, is_admin FROM users WHERE external_id = ?",
                                   (person.external_id,)).fetchone()
    if row is None or row["disabled"]:
        return None
    if admin and not row["is_admin"]:
        with conn:
            conn.execute("UPDATE users SET is_admin = 1 WHERE id = ?", (row["id"],))
    return row["id"]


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
    """
    Which account a request belongs to: with sign-in off, the owner's; otherwise the person the trusted
    proxy signed in, or with the app's own form the session's; or ANONYMOUS.
    """
    current_mode = mode()
    if current_mode == "none":
        return user_id()
    if current_mode.startswith("proxy"):
        if person := proxy_user(scope):
            conn = repeater_db.get_connection()
            try:
                return account_for(conn, person) or ANONYMOUS
            finally:
                conn.close()
        if current_mode == "proxy":
            return ANONYMOUS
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
    row = conn.execute("SELECT id, username, email, is_admin, disabled, source, external_id, "
                       "password_hash IS NOT NULL AS has_password FROM users WHERE id = ?", (uid,)).fetchone()
    return dict(row) if row else None


# --- Managing accounts ---

class AccountError(ValueError):
    """A change that can't be made; the text says why."""


def accounts(conn: sqlite3.Connection) -> list[dict]:
    return [{**dict(r), "is_admin": bool(r["is_admin"]), "disabled": bool(r["disabled"]),
             "has_password": bool(r["has_password"]), "linked": bool(r["linked"])} for r in conn.execute(
        "SELECT id, username, COALESCE(email, '') AS email, is_admin, disabled, source, created_at, "
        "password_hash IS NOT NULL AS has_password, external_id IS NOT NULL AS linked "
        "FROM users ORDER BY username COLLATE NOCASE")]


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
           disabled: bool | None = None, email: str | None = None, password: str | None = None,
           unlink: bool | None = None) -> None:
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
        if unlink:  # the next Authentik sign-in links again by username or email, or makes a new account
            conn.execute("UPDATE users SET external_id = NULL WHERE id = ?", (uid,))
    if disabled or password is not None:
        auth.end_sessions(conn, uid)  # a disabled account or a reset password signs out everywhere


def delete(conn: sqlite3.Connection, uid: int, actor: int) -> None:
    """Delete an account with its settings, keys and sessions, and its RepeaterBook and myGMRS data (no one else may
    see it).
    Its RadioID uploads stay; an admin can delete them."""
    if uid == actor:
        raise AccountError("You can't delete your own account. Ask another admin.")
    if not get(conn, uid):
        raise AccountError("No such account.")
    if _active_admins(conn) == {uid}:
        raise AccountError("This is the last admin. Make someone else an admin first.")
    with conn:
        for table in ("sessions", "user_settings", "user_keys", "codeplug_history", "custom_repeaters"):
            conn.execute(f"DELETE FROM {table} WHERE user_id = ?", (uid,))
        for table in ("fetched_analog", "fetched_digital", "gmrs_repeaters", "rr_freqs"):
            conn.execute(f"DELETE FROM {table} WHERE added_by = ?", (uid,))
        conn.execute("DELETE FROM repeaters WHERE source = 'upload:repeaterbook' AND added_by = ?", (uid,))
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
