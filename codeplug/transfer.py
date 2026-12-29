"""Move an account's data to another copy of CodePlugger, such as a laptop taken into the field.

An export is one ZIP:
- manifest.json: format, version, when, and what is inside;
- tables/<group>.jsonl: one table's rows, the first line the column names, then one JSON list a row;
- files/<n>: the account's My files, described in tables/user_files.jsonl;
- shared/<name>: lists the app keeps as files (BrandMeister's, the Census places);
- NOTICE.txt.

What goes in:
- the account's own: settings and saved choices, its repeaters, codeplug history, My files, its downloads' record and
  RepeaterBook request count, and the data only it sees (RepeaterBook, RadioReference, myGMRS, its uploads);
- the shared lists everyone uses (RadioID, NEDECN, DVRef, TGIF, SystemX, D-STAR, RadioReference's county lists ...),
  and RadioID's contacts if asked.

Never: API keys, passwords, sessions, other accounts' data.

Rules kept on import:
- RepeaterBook's and RadioReference's rows keep the time they were first downloaded, so they are deleted 24 hours
  after that, wherever they are. Rows already older are not imported.
- The account's RepeaterBook requests come too, so the limits (10 a day, one a state) still count them.
- Shared lists replace this copy's only when the import is newer, and only for an admin: on a shared server one
  account can't change what everyone sees. (A copy with no sign-in has one account, an admin.)
"""
from __future__ import annotations

import io
import json
import os
import shutil
import sqlite3
import time
import zipfile
from pathlib import Path

from . import repeater_db, user_files
from .paths import DATA_DIR

FORMAT = "codeplugger-export"
VERSION = 1
MAX_IMPORT = 512 * 1024 * 1024          # bytes of the uploaded ZIP
MAX_UNPACKED = 2 * 1024 * 1024 * 1024   # bytes once unpacked, all members together

# The account's own rows: table, the column naming the account, an extra condition, the key a group is replaced by.
OWN = [
    ("fetched_analog", "added_by", "", "state"),
    ("fetched_digital", "added_by", "", "state"),
    ("rr_freqs", "added_by", "", "ctid"),
    ("gmrs_repeaters", "added_by", "", "state"),
    ("repeaters", "added_by", "source = 'upload:repeaterbook'", "state"),
    ("uploaded_dmr", "added_by", "", "state"),
]
EXPIRE = ("fetched_analog", "fetched_digital", "rr_freqs")   # deleted 24 hours after their first download
# Shared rows, replaced a group at a time when the import's group is newer (by imported_at).
SHARED = [
    ("uploaded_dmr", "added_by IS NULL", "state"),
    ("radioid_digital", "", "state"),
    ("nedecn_repeaters", "", None),
    ("contacts", "", "area"),
]
SHARED_LISTS = ("network_lists", "rr_lists")       # name, value, saved_at: a row is taken when it is newer
SHARED_MERGE = ("own_ids", "own_nxdn")              # added when missing
SHARED_FILES = {  # the name in the ZIP -> where this copy keeps it
    "bm_talkgroups.csv": DATA_DIR / "Talkgroups BrandMeister.csv",
    "us_places.json": DATA_DIR / "us-places.json",
    "bm_devices.json": Path.home() / ".config" / "dmr-codeplug-bm-devices.json",
    "bm_talkgroups.json": Path.home() / ".config" / "dmr-codeplug-bm-talkgroups.json",
    "bm_device_talkgroups.json": Path.home() / ".config" / "dmr-codeplug-bm-device-talkgroups.json",
}

NOTICE = """CodePlugger export: your own data, to bring into your own copy of CodePlugger (My files > Import).

It holds data from RepeaterBook, RadioReference and other sites downloaded for you. It is for your own use only:
don't share this file. RepeaterBook's and RadioReference's data is deleted 24 hours after it was first downloaded,
in this file's copy too. API keys and passwords are never in it: enter your keys again in the other copy.
"""


# What the import's answer calls each part
LABELS = {"own.fetched_analog": "RepeaterBook repeaters", "own.fetched_digital": "RepeaterBook digital repeaters",
          "own.rr_freqs": "RadioReference frequencies", "own.gmrs_repeaters": "myGMRS repeaters",
          "own.repeaters": "uploaded RepeaterBook repeaters", "own.uploaded_dmr": "your uploaded DMR repeaters",
          "uploaded_dmr": "RadioID DMR repeaters", "radioid_digital": "RadioID P25, NXDN and D-STAR repeaters",
          "nedecn_repeaters": "NEDECN repeaters", "contacts": "contacts", "network_lists": "network lists",
          "rr_lists": "RadioReference county lists", "dvref_talkgroups": "DVRef talkgroups"}


class TransferError(ValueError):
    """An export that can't be read. The text is for the user."""


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [c[1] for c in conn.execute(f"PRAGMA table_info({table})")]


def _write_rows(zf: zipfile.ZipFile, name: str, cursor: sqlite3.Cursor) -> int:
    count = 0
    with zf.open(f"tables/{name}.jsonl", "w") as raw, io.TextIOWrapper(raw, "utf-8") as out:
        out.write(json.dumps([d[0] for d in cursor.description]) + "\n")
        for row in cursor:
            out.write(json.dumps(list(row), separators=(",", ":")) + "\n")
            count += 1
    return count


def export(conn: sqlite3.Connection, uid: int, target: Path, contacts: bool = True) -> dict:
    """Write this account's data, and the shared lists, to the ZIP `target`. Answers what is inside."""
    inside: dict[str, int] = {}
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.writestr("NOTICE.txt", NOTICE)
        for table in ("user_settings", "codeplug_history", "custom_repeaters"):
            inside[table] = _write_rows(zf, table, conn.execute(f"SELECT * FROM {table} WHERE user_id = ?", (uid,)))
        for table, owner, extra, _ in OWN:
            inside[f"own.{table}"] = _write_rows(zf, f"own.{table}", conn.execute(
                f"SELECT * FROM {table} WHERE {owner} = ?" + (f" AND {extra}" if extra else ""), (uid,)))
        inside["own.downloads"] = _write_rows(zf, "own.downloads", conn.execute(
            "SELECT * FROM downloads WHERE user_id = ?", (uid,)))
        inside["own.repeaterbook_requests"] = _write_rows(zf, "own.repeaterbook_requests", conn.execute(
            "SELECT * FROM repeaterbook_requests WHERE user_id = ?", (uid,)))
        for table, where, _ in SHARED:
            if table == "contacts" and not contacts:
                continue
            inside[f"shared.{table}"] = _write_rows(zf, f"shared.{table}", conn.execute(
                f"SELECT * FROM {table}" + (f" WHERE {where}" if where else "")))
        for table in (*SHARED_LISTS, *SHARED_MERGE, "dvref_talkgroups", "dvref_data"):
            inside[f"shared.{table}"] = _write_rows(zf, f"shared.{table}", conn.execute(f"SELECT * FROM {table}"))
        inside["shared.downloads"] = _write_rows(zf, "shared.downloads", conn.execute(
            "SELECT at, NULL AS user_id, service, state, ok, message FROM downloads "
            f"WHERE service NOT IN ({','.join('?' * len(_OWN_SERVICES))}) AND ok = 1", _OWN_SERVICES))
        files = user_files.list_files(conn, uid)
        meta = []
        for i, f in enumerate(files):
            try:
                _, path = user_files.read(conn, uid, f["id"])
            except user_files.FileGone:   # listed, but gone from the disk: nothing to bring
                continue
            zf.write(path, f"files/{i}")
            meta.append([i, f["name"], f["kind"], f.get("note") or "", f["created_at"]])
        with zf.open("tables/user_files.jsonl", "w") as raw, io.TextIOWrapper(raw, "utf-8") as out:
            out.write(json.dumps(["n", "name", "kind", "note", "created_at"]) + "\n")
            out.writelines(json.dumps(m) + "\n" for m in meta)
        inside["user_files"] = len(meta)
        shared_files = {}
        for name, path in SHARED_FILES.items():
            if path.is_file():
                zf.write(path, f"shared/{name}")
                shared_files[name] = path.stat().st_mtime
        zf.writestr("manifest.json", json.dumps({
            "format": FORMAT, "version": VERSION, "exported_at": time.time(),
            "tables": inside, "shared_files": shared_files}, indent=1))
    return inside


_OWN_SERVICES = ("repeaterbook", "radioreference", "mygmrs")   # downloads that belong to one account


def _rows(zf: zipfile.ZipFile, name: str):
    """(columns, rows) of tables/<name>.jsonl, or ([], []) when the export has none."""
    try:
        raw = zf.open(f"tables/{name}.jsonl")
    except KeyError:
        return [], []
    with raw, io.TextIOWrapper(raw, "utf-8") as lines:
        try:
            columns = json.loads(next(lines, "[]"))
            rows = [json.loads(line) for line in lines if line.strip()]
        except ValueError:
            raise TransferError(f"The export's {name} list can't be read.")
    if not isinstance(columns, list) or not all(isinstance(c, str) for c in columns) \
            or not all(isinstance(r, list) and len(r) == len(columns) for r in rows):
        raise TransferError(f"The export's {name} list can't be read.")
    for r in rows:
        if not all(v is None or isinstance(v, (str, int, float)) for v in r):
            raise TransferError(f"The export's {name} list can't be read.")
    return columns, rows


def _insert(conn: sqlite3.Connection, table: str, columns: list[str], rows: list[list], set_: dict | None = None,
            skip=("id",), verb: str = "INSERT OR REPLACE") -> int:
    """Rows into `table`, only the columns this copy has (an export from another version may have more or fewer)."""
    have = set(_columns(conn, table))
    keep = [i for i, c in enumerate(columns) if c in have and c not in skip and c not in (set_ or {})]
    names = [columns[i] for i in keep] + list(set_ or {})
    if not rows or not names:
        return 0
    extra = list((set_ or {}).values())
    conn.executemany(f"{verb} INTO {table} ({', '.join(names)}) VALUES ({', '.join('?' * len(names))})",
                     [[r[i] for i in keep] + extra for r in rows])
    return len(rows)


def _groups(columns: list[str], rows: list[list], key: str | None) -> dict:
    if key is None:
        return {None: rows}
    if key not in columns:
        return {}
    k, out = columns.index(key), {}
    for r in rows:
        out.setdefault(r[k], []).append(r)
    return out


def _newest(columns: list[str], rows: list[list]) -> str:
    i = columns.index("imported_at") if "imported_at" in columns else None
    return max((str(r[i] or "") for r in rows), default="") if i is not None else ""


def _key_sql(key: str) -> str:
    return "LOWER(state) = LOWER(?)" if key == "state" else f"{key} IS ?"


def import_(conn: sqlite3.Connection, uid: int, source: Path, admin: bool) -> dict:
    """Bring an export into this account. Answers counts and notes for the user."""
    try:
        zf = zipfile.ZipFile(source)
    except zipfile.BadZipFile:
        raise TransferError("That isn't a CodePlugger export (not a ZIP file).")
    with zf:
        if sum(i.file_size for i in zf.infolist()) > MAX_UNPACKED:
            raise TransferError("That export is too big to bring in.")
        try:
            manifest = json.loads(zf.read("manifest.json"))
        except (KeyError, ValueError):
            raise TransferError("That isn't a CodePlugger export: it has no manifest.json.")
        if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
            raise TransferError("That isn't a CodePlugger export.")
        if not isinstance(manifest.get("version"), int) or manifest["version"] > VERSION:
            raise TransferError("That export was made by a newer CodePlugger: update this copy first.")
        done: dict[str, int] = {}
        notes: list[str] = []
        with conn:
            # Settings and saved choices: the export's replace this account's of the same name
            cols, rows = _rows(zf, "user_settings")
            done["settings"] = _insert(conn, "user_settings", cols, rows, {"user_id": uid})
            cols, rows = _rows(zf, "codeplug_history")
            have = {(r[0], r[1]) for r in conn.execute("SELECT firmware, at FROM codeplug_history WHERE user_id = ?", (uid,))}
            if cols:
                f, a = cols.index("firmware"), cols.index("at")
                rows = [r for r in rows if (r[f], r[a]) not in have]
            done["codeplug history"] = _insert(conn, "codeplug_history", cols, rows, {"user_id": uid}, verb="INSERT")
            cols, rows = _rows(zf, "custom_repeaters")
            if cols:
                same = ("mode", "name", "callsign", "state", "rx_freq", "tx_freq")
                idx = [cols.index(c) for c in same]
                have = {tuple(r) for r in conn.execute(f"SELECT {', '.join(same)} FROM custom_repeaters WHERE user_id = ?", (uid,))}
                count = len(have)
                rows = [r for r in rows if tuple(r[i] for i in idx) not in have][:max(0, 500 - count)]
            done["your repeaters"] = _insert(conn, "custom_repeaters", cols, rows, {"user_id": uid}, verb="INSERT")

            # The account's own data, a state (or county) at a time, unless this copy has a newer one
            for table, owner, extra, key in OWN:
                cols, rows = _rows(zf, f"own.{table}")
                n = 0
                for k, group in _groups(cols, rows, key).items():
                    where = f"{owner} = ? AND {_key_sql(key)}" + (f" AND {extra}" if extra else "")
                    local = conn.execute(f"SELECT MAX(imported_at) FROM {table} WHERE {where}", (uid, k)).fetchone()[0]
                    if local and local > _newest(cols, group):
                        continue
                    conn.execute(f"DELETE FROM {table} WHERE {where}", (uid, k))
                    n += _insert(conn, table, cols, group, {owner: uid})
                done[LABELS[f"own.{table}"]] = n
            for table in EXPIRE:   # RepeaterBook's agreement: at most 24 hours after the first download
                conn.execute(f"DELETE FROM {table} WHERE imported_at <= datetime('now', '-24 hours')")
            for table, cols_rows in (("downloads", _rows(zf, "own.downloads")),
                                     ("repeaterbook_requests", _rows(zf, "own.repeaterbook_requests"))):
                cols, rows = cols_rows
                if not cols:
                    continue
                key_cols = [c for c in ("at", "requested_at", "service", "state") if c in cols]
                have = {tuple(r) for r in conn.execute(f"SELECT {', '.join(key_cols)} FROM {table} WHERE user_id = ?", (uid,))}
                idx = [cols.index(c) for c in key_cols]
                rows = [r for r in rows if tuple(r[i] for i in idx) not in have]
                _insert(conn, table, cols, rows, {"user_id": uid}, verb="INSERT")

            # My files
            cols, rows = _rows(zf, "user_files")
            kept = skipped = 0
            for n, name, kind, note, _ in rows if cols else []:
                try:
                    data = zf.read(f"files/{int(n)}")
                except (KeyError, ValueError):
                    continue
                if kind not in user_files.KINDS or user_files.find_same(conn, uid, kind, data):
                    skipped += 1
                    continue
                try:
                    user_files.save(conn, uid, kind, str(name), data, str(note or ""))
                    kept += 1
                except user_files.FileError as e:
                    notes.append(f"My files: {e}")
                    break
            done["my files"] = kept

            # The shared lists: an admin's import, when newer than this copy's
            if not admin:
                if any(n.startswith(("tables/shared.", "shared/")) for n in zf.namelist()):
                    notes.append("The shared lists (RadioID, NEDECN, DVRef ...) were not brought in: on a shared "
                                 "server only an admin can replace what everyone sees.")
            else:
                for table, where, key in SHARED:
                    cols, rows = _rows(zf, f"shared.{table}")
                    n = 0
                    for k, group in _groups(cols, rows, key).items():
                        cond = " AND ".join(x for x in (where, _key_sql(key) if key else "") if x) or "1 = 1"
                        args = (k,) if key else ()
                        local = conn.execute(f"SELECT MAX(imported_at) FROM {table} WHERE {cond}", args).fetchone()[0]
                        if local and local > _newest(cols, group):
                            continue
                        conn.execute(f"DELETE FROM {table} WHERE {cond}", args)
                        n += _insert(conn, table, cols, group, skip=("id", "added_by") if table == "uploaded_dmr" else ("id",))
                    done[LABELS[table]] = n
                for table in SHARED_LISTS:
                    cols, rows = _rows(zf, f"shared.{table}")
                    if not cols:
                        continue
                    i, t = cols.index("name"), cols.index("saved_at")
                    have = dict(conn.execute(f"SELECT name, saved_at FROM {table}"))
                    done[LABELS[table]] = _insert(conn, table, cols, [r for r in rows if (r[t] or 0) > have.get(r[i], -1)])
                for table in SHARED_MERGE:
                    cols, rows = _rows(zf, f"shared.{table}")
                    _insert(conn, table, cols, rows, verb="INSERT OR IGNORE")
                cols, rows = _rows(zf, "shared.dvref_talkgroups")
                newest = lambda svc, db: (db.execute("SELECT MAX(at) FROM downloads WHERE service = ? AND ok = 1",
                                                     (svc,)).fetchone()[0] or 0)
                _, dl_rows = dl = _rows(zf, "shared.downloads")
                file_dvref = max((r[dl[0].index("at")] for r in dl_rows
                                  if r[dl[0].index("service")] == "dvref"), default=0) if dl[0] else 0
                if cols and file_dvref > newest("dvref", conn):
                    conn.execute("DELETE FROM dvref_talkgroups")
                    done[LABELS["dvref_talkgroups"]] = _insert(conn, "dvref_talkgroups", cols, rows)
                    dcols, drows = _rows(zf, "shared.dvref_data")
                    _insert(conn, "dvref_data", dcols, drows)
                if dl[0]:   # so the download boxes say how old the lists are
                    have = {tuple(r) for r in conn.execute("SELECT at, service, state FROM downloads")}
                    a, s, st = (dl[0].index(c) for c in ("at", "service", "state"))
                    _insert(conn, "downloads", dl[0], [r for r in dl_rows if (r[a], r[s], r[st]) not in have],
                            verb="INSERT")
                times = manifest.get("shared_files") if isinstance(manifest.get("shared_files"), dict) else {}
                for name, path in SHARED_FILES.items():
                    if f"shared/{name}" not in zf.namelist():
                        continue
                    when = times.get(name) if isinstance(times.get(name), (int, float)) else 0
                    if path.is_file() and path.stat().st_mtime >= when:
                        continue
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(f"shared/{name}") as src, open(path, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    if when:
                        os.utime(path, (when, when))
                    done["BrandMeister and Census files"] = done.get("BrandMeister and Census files", 0) + 1
    return {"imported": {k: v for k, v in done.items() if v}, "notes": notes}
