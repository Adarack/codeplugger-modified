"""
Signing in with the app's own form (CODEPLUGGER_AUTH=local).

Passwords are stored as scrypt hashes. A session is a random token in an HttpOnly, SameSite=Strict
cookie; the database keeps only its SHA-256, so a copy of the database cannot be used to sign in.
"""
import base64
import hashlib
import hmac
import re
import secrets
import sqlite3
import threading
import time

COOKIE = "codeplugger_session"
SESSION_DAYS = 30                 # a session not used for this long ends
MIN_PASSWORD = 10
MAX_PASSWORD = 1024
USERNAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@-]{0,63}")

_N, _R, _P = 2 ** 14, 8, 1        # scrypt cost: about 50 ms and 16 MB a check


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    b64 = lambda b: base64.b64encode(b).decode()
    return f"scrypt${_N}${_R}${_P}${b64(salt)}${b64(digest)}"


_DUMMY = hash_password(secrets.token_urlsafe(16))  # checked when there is no such account, so timing doesn't tell


def check_password(password: str, stored: str | None) -> bool:
    try:
        kind, n, r, p, salt, digest = (stored or _DUMMY).split("$")
        if kind != "scrypt":
            return False
        got = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                             dklen=len(base64.b64decode(digest)))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got, base64.b64decode(digest)) and stored is not None


def password_problem(password: str) -> str:
    """Why a new password can't be used, or "" when it can."""
    if len(password) < MIN_PASSWORD:
        return f"Use at least {MIN_PASSWORD} characters."
    if len(password) > MAX_PASSWORD:
        return "That password is too long."
    return ""


def username_problem(name: str) -> str:
    if not USERNAME.fullmatch(name or ""):
        return "Use 1 to 64 letters, digits, dots, dashes, underscores or @, starting with a letter or digit."
    return ""


# --- Sessions ---

def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_session(conn: sqlite3.Connection, uid: int, now: float | None = None) -> str:
    now = time.time() if now is None else now
    token = secrets.token_urlsafe(32)
    with conn:
        conn.execute("DELETE FROM sessions WHERE last_seen < ?", (now - SESSION_DAYS * 86400,))
        conn.execute("INSERT INTO sessions (token, user_id, created_at, last_seen) VALUES (?, ?, ?, ?)",
                     (_digest(token), uid, now, now))
    return token


def session_user(conn: sqlite3.Connection, token: str, now: float | None = None) -> int | None:
    """The active account a session token belongs to. Using a session keeps it going."""
    if not token or len(token) > 100:
        return None
    now = time.time() if now is None else now
    row = conn.execute("SELECT s.user_id, s.last_seen FROM sessions s JOIN users u ON u.id = s.user_id "
                       "WHERE s.token = ? AND u.disabled = 0", (_digest(token),)).fetchone()
    if not row or row[1] < now - SESSION_DAYS * 86400:
        return None
    if row[1] < now - 3600:  # write at most once an hour
        with conn:
            conn.execute("UPDATE sessions SET last_seen = ? WHERE token = ?", (now, _digest(token)))
    return row[0]


def end_session(conn: sqlite3.Connection, token: str) -> None:
    with conn:
        conn.execute("DELETE FROM sessions WHERE token = ?", (_digest(token or ""),))


def end_sessions(conn: sqlite3.Connection, uid: int, keep: str = "") -> None:
    """Sign an account out everywhere, except the session given."""
    with conn:
        conn.execute("DELETE FROM sessions WHERE user_id = ? AND token != ?", (uid, _digest(keep) if keep else ""))


# --- Failed sign-ins ---

FAIL_WINDOW = 15 * 60
FAILS_PER_NAME = 5
FAILS_PER_ADDRESS = 20
_failures: dict[str, list[float]] = {}
_failures_lock = threading.Lock()


def _recent(key: str, now: float) -> list[float]:
    times = [t for t in _failures.get(key, []) if t > now - FAIL_WINDOW]
    if times:
        _failures[key] = times
    else:
        _failures.pop(key, None)
    return times


def blocked_for(name: str, address: str, now: float | None = None) -> float:
    """Seconds until another sign-in may be tried for this name or from this address; 0 if now."""
    now = time.time() if now is None else now
    with _failures_lock:
        waits = []
        for key, limit in ((f"name:{name.lower()}", FAILS_PER_NAME), (f"addr:{address}", FAILS_PER_ADDRESS)):
            times = _recent(key, now)
            if len(times) >= limit:
                waits.append(times[-limit] + FAIL_WINDOW - now)
        return max(waits, default=0.0)


def note_failure(name: str, address: str, now: float | None = None) -> None:
    now = time.time() if now is None else now
    with _failures_lock:
        for key in (f"name:{name.lower()}", f"addr:{address}"):
            _failures.setdefault(key, []).append(now)


def forget_failures(name: str) -> None:
    with _failures_lock:
        _failures.pop(f"name:{name.lower()}", None)


# --- First admin ---

_setup_code = ""
_setup_lock = threading.Lock()


def setup_code() -> str:
    """A code printed to the server's log, needed to create the first admin, so only whoever runs the server can."""
    global _setup_code
    with _setup_lock:
        if not _setup_code:
            _setup_code = "-".join(secrets.token_hex(3) for _ in range(3))
            print(f"[setup] No admin can sign in yet. Open the app and create one with this setup code: {_setup_code}",
                  flush=True)
        return _setup_code


def check_setup_code(code: str) -> bool:
    return bool(_setup_code) and hmac.compare_digest((code or "").strip().lower().encode(), _setup_code.encode())


def forget_setup_code() -> None:
    global _setup_code
    with _setup_lock:
        _setup_code = ""
