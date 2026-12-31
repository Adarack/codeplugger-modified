"""
What each generated codeplug held, so the next one can be compared with it: a codeplug that suddenly has far fewer
zones or channels (expired RepeaterBook data, a search that found nothing) is flagged before it reaches the radio.
"""
from __future__ import annotations

import json
import sqlite3
import time

from .models import Codeplug

KEEP = 20          # summaries kept per account and firmware
MODES = ("dmr", "fm", "nxdn", "p25", "ysf", "m17", "dstar")
LABELS = {"zones": "zones", "dmr": "DMR channels", "fm": "FM channels", "nxdn": "NXDN channels",
          "p25": "P25 channels", "ysf": "YSF channels", "m17": "M17 channels",
          "dstar": "D-STAR channels", "contacts": "contacts"}


def summarize(codeplug: Codeplug, reflectors: dict | None = None) -> dict:
    """Counts by mode and the zone names. Other modes are the hotspot reflectors chosen, one channel each."""
    out = {"zones": len(codeplug.zones),
           "dmr": sum(ch.channel_type == "Digital" for ch in codeplug.channels),
           "fm": sum(ch.channel_type == "Analog" for ch in codeplug.channels),
           "contacts": len(codeplug.address_book or []),
           "zone_names": [z.name for z in codeplug.zones]}
    for kind in ("nxdn", "p25", "ysf", "m17", "dstar"):
        out[kind] = len((reflectors or {}).get(kind) or [])
    return out


def compare(before: dict, after: dict) -> dict:
    """What changed, and warnings for big drops: a count down by a quarter or more (at least 3 zones or 5 channels
    or contacts), or anything that went to none."""
    changes, warnings = {}, []
    for key, label in LABELS.items():
        b, a = int(before.get(key) or 0), int(after.get(key) or 0)
        if a == b:
            continue
        changes[key] = [b, a]
        if b and not a:
            warnings.append(f"No {label} now: the last one had {b}.")
        elif a < b and b - a >= (3 if key == "zones" else 5) and (b - a) / b >= 0.25:
            warnings.append(f"{label[0].upper() + label[1:]} fell from {b} to {a}.")
    old, new = before.get("zone_names") or [], after.get("zone_names") or []
    gone = [n for n in old if n not in set(new)]
    added = [n for n in new if n not in set(old)]
    return {"changes": changes, "warnings": warnings, "zones_gone": gone[:30], "zones_added": added[:30],
            "more_gone": max(0, len(gone) - 30), "more_added": max(0, len(added) - 30)}


def last(conn: sqlite3.Connection, uid: int, firmware: str) -> dict | None:
    row = conn.execute("SELECT at, summary FROM codeplug_history WHERE user_id = ? AND firmware = ? "
                       "ORDER BY at DESC, id DESC LIMIT 1", (uid, firmware)).fetchone()
    return {"at": row[0], **json.loads(row[1])} if row else None


def zone_names(conn: sqlite3.Connection, uid: int, firmware: str) -> set[str]:
    """Every zone name in this account's recorded codeplugs for this firmware: the zones this app made, so that a
    zone in a WaveX project with none of these names is one the user made (csv_export keeps those)."""
    out: set[str] = set()
    for (summary,) in conn.execute("SELECT summary FROM codeplug_history WHERE user_id = ? AND firmware = ?",
                                   (uid, firmware)):
        try:
            out.update(str(n) for n in json.loads(summary).get("zone_names") or [])
        except (ValueError, AttributeError):
            continue
    return out


def record(conn: sqlite3.Connection, uid: int, firmware: str, summary: dict) -> dict | None:
    """Save this codeplug's summary and answer how it differs from the last one (None if it is the first)."""
    before = last(conn, uid, firmware)
    with conn:
        conn.execute("INSERT INTO codeplug_history (user_id, firmware, at, summary) VALUES (?, ?, ?, ?)",
                     (uid, firmware, time.time(), json.dumps(summary)))
        conn.execute("DELETE FROM codeplug_history WHERE user_id = ? AND firmware = ? AND id NOT IN "
                     "(SELECT id FROM codeplug_history WHERE user_id = ? AND firmware = ? ORDER BY at DESC, id DESC "
                     "LIMIT ?)", (uid, firmware, uid, firmware, KEEP))
    return None if before is None else {"previous_at": before["at"], **compare(before, summary)}
