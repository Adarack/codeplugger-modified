"""
The user's own API keys.

Looked up in the environment first, then in keys.json in the data folder, which
only its owner can read. Keys go to the site they belong to and nowhere else:
never log them or return them to the browser.
"""

import json
import os
import pathlib
import re

from .paths import DATA_DIR

KEYS_PATH = DATA_DIR / "keys.json"

# name -> environment variable
NAMES = {
    "radioid":                 "RADIOID_API_KEY",
    "repeaterbook":            "REPEATERBOOK_API_TOKEN",
    "repeaterbook_user_agent": "REPEATERBOOK_USER_AGENT",
    "brandmeister":            "BM_API_KEY",
}


def _saved() -> dict:
    try:
        data = json.loads(KEYS_PATH.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _older_file() -> str:
    """BrandMeister key in the file earlier versions used."""
    try:
        data = json.loads((pathlib.Path.home() / ".config" / "dmr-codeplug.json").read_text())
        return data.get("brandmeister_api_key", "")
    except (OSError, ValueError, AttributeError):
        return ""


def find(name: str) -> tuple[str, str]:
    """Return (key, where it came from): "environment", "saved", "file" or "" when there is none."""
    if value := os.environ.get(NAMES[name], "").strip():
        return value, "environment"
    if value := _saved().get(name, ""):
        return value, "saved"
    if name == "brandmeister" and (value := _older_file()):
        return value, "file"
    return "", ""


def get(name: str) -> str:
    return find(name)[0]


def save(values: dict[str, str]) -> None:
    """Save keys. An empty value removes that key."""
    for name, value in values.items():
        allowed = r"[ -~]{0,300}" if name.endswith("user_agent") else r"[!-~]{0,4096}"
        if name not in NAMES or not re.fullmatch(allowed, value):
            raise ValueError("That does not look like a valid key.")
    data = {k: v for k, v in {**_saved(), **values}.items() if v}
    KEYS_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = KEYS_PATH.with_suffix(".tmp")
    temporary.unlink(missing_ok=True)
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        json.dump(data, f)
    temporary.replace(KEYS_PATH)
