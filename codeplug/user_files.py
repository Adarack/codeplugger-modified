"""
Each account's own files on the server: the codeplugs it generated, and the radio files it
uploaded (a factory CPS .data save, a WaveX project). Only the account itself sees them.

The files are kept on disk beside the database (user-files/<account>/<random name>), with
a row each in user_files for the name shown, the kind and the size.
"""
from __future__ import annotations

import json
import re
import secrets
import shutil
import sqlite3
import struct
import time
from pathlib import Path

from . import csv_export, repeater_db

KINDS = {
    "codeplug": "Codeplug",            # a ZIP this app generated
    "factory": "Factory CPS file",     # Baofeng's CPS save (.data)
    "wavex": "WaveX project",          # the WaveX CPS's Backups > Save project (.json)
}
EXTENSIONS = {"codeplug": ".zip", "factory": ".data", "wavex": ".json"}
MAX_FILES = 100                        # per account
MAX_TOTAL = 500 * 1024 * 1024          # bytes per account
MAX_UPLOAD = csv_export.WAVEX_PROJECT_MAX
NAME_LEN = 100

# Baofeng's CPS save for the DM-32UV: always this size, the firmware tag at 0x30, the channel count at 0x21000
FACTORY_SIZE = 0xA1000
FACTORY_TAG_AT, FACTORY_CHANNELS_AT = 0x30, 0x21000


class FileError(ValueError):
    """Something the person can fix; the message says what."""


class FileGone(FileError):
    """The file isn't there (deleted, or missing on disk): a 404."""


def files_dir() -> Path:
    return repeater_db.DB_PATH.parent / "user-files"


def _path(uid: int, stored: str) -> Path:
    return files_dir() / str(int(uid)) / stored


def clean_name(name: str, kind: str) -> str:
    """A name to show and download as: no folders or odd characters, the kind's extension."""
    name = Path(str(name or "").replace("\\", "/")).name
    name = re.sub(r"[^A-Za-z0-9 ._()+-]", "_", name).strip(" .")
    ext = EXTENSIONS[kind]
    stem = name[: -len(ext)] if name.lower().endswith(ext) else name
    stem = stem[: NAME_LEN - len(ext)].strip(" .") or KINDS[kind].replace(" ", "_")
    return stem + ext


def describe_upload(name: str, data: bytes) -> tuple[str, str]:
    """
    The kind of an uploaded radio file and a short note about it, or FileError.
    Accepted: a factory CPS .data save, or a WaveX project read from a radio.
    """
    if name.lower().endswith(".json") or data[:1] in (b"{", b" ", b"\n", b"\r", b"\t"):
        try:
            project = json.loads(data.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise FileError("That .json file is not a WaveX project: it doesn't read as JSON.")
        try:
            csv_export.check_wavex_project(project)
        except csv_export.WaveXProjectError as e:
            raise FileError(str(e))
        ident = project["identity"]
        parts = [f"{ident['call']}, DMR ID {ident['dmrId']}"]
        if project.get("radioFirmware"):
            parts.append(f"WaveX {project['radioFirmware']}")
        n_zones, n_records = len(project.get("zones") or []), len(project.get("records") or [])
        parts.append(f"{n_zones} zone{'s' * (n_zones != 1)}, {n_records} channel{'s' * (n_records != 1)}")
        return "wavex", ", ".join(parts)
    if len(data) == FACTORY_SIZE and data[FACTORY_TAG_AT:FACTORY_TAG_AT + 5] == b"DM32.":
        tag = data[FACTORY_TAG_AT:FACTORY_TAG_AT + 16].split(b"\0")[0].decode("ascii", "replace")
        channels = struct.unpack_from("<H", data, FACTORY_CHANNELS_AT)[0]
        return "factory", f"DM-32UV, {tag}" + (f", {channels} channels" if 0 < channels <= 4000 else "")
    raise FileError("Only a Baofeng CPS save for the DM-32UV (.data) or a WaveX project (.json) can be uploaded here.")


def _usage(conn: sqlite3.Connection, uid: int) -> tuple[int, int]:
    row = conn.execute("SELECT COUNT(*), COALESCE(SUM(size), 0) FROM user_files WHERE user_id = ?", (uid,)).fetchone()
    return row[0], row[1]


def usage(conn: sqlite3.Connection, uid: int) -> dict:
    count, total = _usage(conn, uid)
    return {"files": count, "bytes": total, "max_files": MAX_FILES, "max_bytes": MAX_TOTAL}


def save(conn: sqlite3.Connection, uid: int, kind: str, name: str, data: bytes, note: str = "") -> dict:
    """Keep a file for this account; FileError when it is over the account's room."""
    if kind not in KINDS:
        raise FileError(f"{kind!r} isn't a kind of file this app keeps (kinds: {', '.join(KINDS)}).")
    count, total = _usage(conn, uid)
    if count >= MAX_FILES:
        raise FileError(f"You have {MAX_FILES} files kept, the most an account can have. Delete some first.")
    if total + len(data) > MAX_TOTAL:
        raise FileError(f"Your files would take more than {MAX_TOTAL // (1024 * 1024)} MB. Delete some first.")
    stored = secrets.token_hex(16) + EXTENSIONS[kind]
    path = _path(uid, stored)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    tmp.write_bytes(data)
    tmp.replace(path)
    try:
        with conn:
            cur = conn.execute(
                "INSERT INTO user_files (user_id, name, kind, size, created_at, note, stored) VALUES (?,?,?,?,?,?,?)",
                (uid, clean_name(name, kind), kind, len(data), time.time(), note[:200], stored))
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return get(conn, uid, cur.lastrowid)


def find_same(conn: sqlite3.Connection, uid: int, kind: str, data: bytes) -> dict | None:
    """This account's kept file with exactly these bytes, if any: choosing the same file again doesn't keep a copy."""
    for row in conn.execute("SELECT * FROM user_files WHERE user_id = ? AND kind = ? AND size = ? ORDER BY id DESC",
                            (uid, kind, len(data))):
        path = _path(uid, row["stored"])
        try:
            if path.read_bytes() == data:
                return _public(row)
        except OSError:
            continue
    return None


def _public(row: sqlite3.Row) -> dict:
    return {"id": row["id"], "name": row["name"], "kind": row["kind"], "kind_label": KINDS[row["kind"]],
            "size": row["size"], "created_at": row["created_at"], "note": row["note"]}


def list_files(conn: sqlite3.Connection, uid: int) -> list[dict]:
    rows = conn.execute("SELECT * FROM user_files WHERE user_id = ? ORDER BY created_at DESC, id DESC", (uid,))
    return [_public(r) for r in rows]


def _row(conn: sqlite3.Connection, uid: int, fid: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM user_files WHERE id = ? AND user_id = ?", (fid, uid)).fetchone()
    if row is None:  # someone else's file reads as missing too
        raise FileGone("That file isn't in your files any more: it may have been deleted. Reload the page.")
    return row


def get(conn: sqlite3.Connection, uid: int, fid: int) -> dict:
    return _public(_row(conn, uid, fid))


def read(conn: sqlite3.Connection, uid: int, fid: int) -> tuple[dict, Path]:
    """The file's details and where it is on disk."""
    row = _row(conn, uid, fid)
    path = _path(uid, row["stored"])
    if not path.is_file():
        raise FileGone("That file is listed but missing on the server's disk. Delete it from My files and keep it again.")
    return _public(row), path


def rename(conn: sqlite3.Connection, uid: int, fid: int, name: str) -> dict:
    row = _row(conn, uid, fid)
    if not str(name or "").strip():
        raise FileError("Give the file a name.")
    with conn:
        conn.execute("UPDATE user_files SET name = ? WHERE id = ?", (clean_name(name, row["kind"]), fid))
    return get(conn, uid, fid)


def delete(conn: sqlite3.Connection, uid: int, fid: int) -> None:
    row = _row(conn, uid, fid)
    with conn:
        conn.execute("DELETE FROM user_files WHERE id = ?", (fid,))
    _path(uid, row["stored"]).unlink(missing_ok=True)


def delete_all(conn: sqlite3.Connection, uid: int) -> None:
    """Everything an account kept, when the account is deleted."""
    with conn:
        conn.execute("DELETE FROM user_files WHERE user_id = ?", (uid,))
    shutil.rmtree(files_dir() / str(int(uid)), ignore_errors=True)
