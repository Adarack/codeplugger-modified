"""
RadioFoundry's own Codeplug Editor code opens our codeplug.yaml, finds nothing wrong and encodes it.

Needs Node and a checkout of github.com/radiofoundry/radiofoundry (its site/ folder) named by RADIOFOUNDRY_SITE.
CI checks it out at a pinned commit (.github/workflows/test.yml); elsewhere the test is skipped.
"""
import json
import os
import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from tests.test_radiofoundry import load
from tests.test_wavex import REPEATERS, REQUEST, SAVED_REFLECTORS
from web.app import app

SITE = os.environ.get("RADIOFOUNDRY_SITE", "")
READY = bool(SITE and Path(SITE, "static/js/codeplug/qdmr.js").is_file() and shutil.which("node"))
# CI sets RADIOFOUNDRY_REQUIRED, so a broken checkout fails there instead of being skipped
pytestmark = pytest.mark.skipif(not READY and not os.environ.get("RADIOFOUNDRY_REQUIRED"),
                                reason="needs Node and RADIOFOUNDRY_SITE (a radiofoundry checkout's site folder)")


def test_radiofoundry_opens_validates_and_encodes_our_codeplug(tmp_path):
    assert READY, f"RADIOFOUNDRY_SITE={SITE!r} has no static/js/codeplug/qdmr.js, or Node is missing"
    import io
    import zipfile
    with patch("web.app._repeaters_in", return_value=REPEATERS), \
            patch("codeplug.repeater_db.dvref_reflectors", return_value=SAVED_REFLECTORS):
        r = TestClient(app).post("/api/generate", json={
            **REQUEST, "firmware": "radiofoundry", "hotspot_freq": 439.755, "hotspot_tx_freq": 434.755,
            "nxdn_id": 12345, "reflectors": {"p25": ["10200"], "nxdn": ["65000"]}})
    assert r.status_code == 200, r.text
    text = zipfile.ZipFile(io.BytesIO(r.content)).read("codeplug.yaml").decode()
    (tmp_path / "codeplug.yaml").write_text(text)
    ours = load(text)

    run = subprocess.run(["node", str(Path(__file__).with_name("radiofoundry_check.mjs")), SITE,
                          str(tmp_path / "codeplug.yaml")], capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stderr
    got = json.loads(run.stdout.strip().splitlines()[-1])
    assert got["validate"] == [], got["validate"]
    assert "encodeError" not in got and got["encoded"], got
    assert got["channels"] == len(ours["channels"]) and got["zones"] == len(ours["zones"])
    assert not (got["imported"] or {}).get("notes"), got["imported"]
    assert got["dmrId"] == REQUEST["dmr_id"]
    assert got["modeSettings"]["NXDN"]["unitId"] == 12345
    assert {"P25", "NXDN"} <= set(got["channelKinds"])     # the hotspot reflector channels kept their modes
