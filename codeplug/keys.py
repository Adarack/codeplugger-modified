"""
Each account's own API keys.

Saved in the database, encrypted with this server's secret (CODEPLUGGER_SECRET, or secret.key in
the data folder, which only its owner can read). Keys go to the site they belong to and nowhere
else: never log them or return them to the browser.

With sign-in turned off there is one account, and as before a key can also come from the
environment, or for BrandMeister from the file an earlier version used.
"""

import json
import os
import pathlib
import re

from cryptography.fernet import Fernet, InvalidToken

from . import repeater_db, users
from .paths import DATA_DIR

KEYS_PATH = DATA_DIR / "keys.json"      # where a single-user install kept its keys; read once, to move them
SECRET_PATH = DATA_DIR / "secret.key"

# name -> environment variable
NAMES = {
    "radioid":                 "RADIOID_API_KEY",
    "repeaterbook":            "REPEATERBOOK_API_TOKEN",
    "brandmeister":            "BM_API_KEY",
    "dvref":                   "DVREF_API_TOKEN",
    "wpsd":                    "WPSD_API_TOKEN",     # the user's own hotspot (codeplug/wpsd.py)
}


def _fernet() -> Fernet:
    if secret := os.environ.get("CODEPLUGGER_SECRET", "").strip():
        return Fernet(secret.encode())
    try:
        return Fernet(SECRET_PATH.read_bytes().strip())
    except FileNotFoundError:
        pass
    SECRET_PATH.parent.mkdir(parents=True, exist_ok=True)
    secret = Fernet.generate_key()
    try:
        with os.fdopen(os.open(SECRET_PATH, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(secret)
    except FileExistsError:  # made by another request at the same moment
        return Fernet(SECRET_PATH.read_bytes().strip())
    return Fernet(secret)


def _check(name: str, value: str) -> None:
    if name not in NAMES:
        raise ValueError(f"{name!r} isn't a service this app keeps a key for.")
    if len(value) > 4096:
        raise ValueError("That key is too long to be a real key (over 4096 characters).")
    if not re.fullmatch(r"[!-~]*", value):
        raise ValueError("That key has spaces or characters a key can't have. Copy it again, without spaces or "
                         "line breaks.")


def _store(conn, uid: int, name: str, value: str) -> None:
    conn.execute("INSERT OR REPLACE INTO user_keys (user_id, service, value) VALUES (?, ?, ?)",
                 (uid, name, _fernet().encrypt(value.encode())))


def _saved(uid: int, name: str) -> str:
    conn = repeater_db.get_connection()
    try:
        row = conn.execute("SELECT value FROM user_keys WHERE user_id = ? AND service = ?", (uid, name)).fetchone()
    finally:
        conn.close()
    if not row:
        return ""
    try:
        return _fernet().decrypt(row[0]).decode()
    except InvalidToken:  # saved under another secret: as good as no key
        return ""


def _older_file() -> str:
    """BrandMeister key in the file earlier versions used."""
    try:
        data = json.loads((pathlib.Path.home() / ".config" / "dmr-codeplug.json").read_text())
        return data.get("brandmeister_api_key", "")
    except (OSError, ValueError, AttributeError):
        return ""


def find(name: str) -> tuple[str, str]:
    """Return (key, where it came from): "environment", "saved", "file" or "" when there is none."""
    single = users.mode() == "none"  # with accounts, everyone uses their own key
    if single and (value := os.environ.get(NAMES[name], "").strip()):
        return value, "environment"
    if value := _saved(users.user_id(), name):
        return value, "saved"
    if single and name == "brandmeister" and (value := _older_file()):
        return value, "file"
    return "", ""


def get(name: str) -> str:
    return find(name)[0]


def save(values: dict[str, str]) -> None:
    """Save the current account's keys. An empty value removes that key."""
    for name, value in values.items():
        _check(name, value)
    uid = users.user_id()
    conn = repeater_db.get_connection()
    try:
        with conn:
            for name, value in values.items():
                if value:
                    _store(conn, uid, name, value)
                else:
                    conn.execute("DELETE FROM user_keys WHERE user_id = ? AND service = ?", (uid, name))
    finally:
        conn.close()


def migrate_file(conn, uid: int) -> None:
    """Move the keys a single-user install saved in keys.json to this account. The file is left as it was."""
    try:
        data = json.loads(KEYS_PATH.read_text())
    except (OSError, ValueError):
        return
    if not isinstance(data, dict):
        return
    with conn:
        for name, value in data.items():
            if name in NAMES and isinstance(value, str) and value:
                try:
                    _check(name, value)
                except ValueError:
                    continue
                if not conn.execute("SELECT 1 FROM user_keys WHERE user_id = ? AND service = ?", (uid, name)).fetchone():
                    _store(conn, uid, name, value)
