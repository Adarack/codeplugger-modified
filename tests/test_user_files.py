"""My files: each account's generated codeplugs and uploaded radio files."""
import io
import json
import struct
import zipfile
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from codeplug import repeater_db, user_files, users
from tests.test_wavex import PROJECT, REPEATERS, REQUEST, project
from web.app import app

client = TestClient(app)


def factory_data(channels=203):
    data = bytearray(user_files.FACTORY_SIZE)
    data[0x30:0x30 + 16] = b"DM32.01.L01.048\0"
    struct.pack_into("<H", data, user_files.FACTORY_CHANNELS_AT, channels)
    return bytes(data)


@pytest.fixture(autouse=True)
def empty():
    """Start each test with no kept files for anyone."""
    conn = repeater_db.get_connection()
    try:
        for uid in {r[0] for r in conn.execute("SELECT DISTINCT user_id FROM user_files")}:
            user_files.delete_all(conn, uid)
    finally:
        conn.close()


def put(name, data):
    return client.put("/api/files", params={"name": name}, content=data)


def test_upload_list_download_rename_and_delete():
    r = put("Baofeng_DM-32UV.data", factory_data())
    assert r.status_code == 200, r.text
    saved = r.json()["saved"]
    assert (saved["kind"], saved["name"]) == ("factory", "Baofeng_DM-32UV.data")
    assert saved["note"] == "DM-32UV, DM32.01.L01.048, 203 channels"
    r = put("../../etc/my radio?.json", json.dumps(PROJECT).encode())
    w = r.json()["saved"]
    assert (w["kind"], w["name"]) == ("wavex", "my radio_.json")
    assert w["note"] == "KQ9I, DMR ID 3179879, WaveX 1.8, 1 zone, 1 channel"
    listing = client.get("/api/files").json()
    assert [f["name"] for f in listing["files"]] == ["my radio_.json", "Baofeng_DM-32UV.data"]
    assert listing["usage"]["files"] == 2 and listing["usage"]["bytes"] == saved["size"] + w["size"]
    got = client.get(f"/api/files/{saved['id']}")
    assert got.content == factory_data() and 'filename="Baofeng_DM-32UV.data"' in got.headers["content-disposition"]
    renamed = client.patch(f"/api/files/{w['id']}", json={"name": "Shack radio"}).json()
    assert "Shack radio.json" in [f["name"] for f in renamed["files"]]
    after = client.delete(f"/api/files/{saved['id']}").json()
    assert [f["id"] for f in after["files"]] == [w["id"]]
    assert client.get(f"/api/files/{saved['id']}").status_code == 404


def test_only_radio_files_are_accepted():
    assert "Only a Baofeng CPS save" in put("notes.txt", b"hello").json()["detail"]
    assert "Only a Baofeng CPS save" in put("short.data", factory_data()[:4096]).json()["detail"]
    assert "doesn't read as JSON" in put("x.json", b"{not json").json()["detail"]
    unread = json.dumps(project(identity={"call": "", "dmrId": 0})).encode()
    assert "call sign and DMR ID" in put("p.json", unread).json()["detail"]
    assert client.get("/api/files").json()["files"] == []


def test_someone_elses_files_stay_hidden():
    conn = repeater_db.get_connection()
    try:
        theirs = user_files.save(conn, 987654, "factory", "theirs.data", factory_data())
    finally:
        conn.close()
    assert client.get("/api/files").json()["files"] == []
    assert client.get(f"/api/files/{theirs['id']}").status_code == 404
    assert client.delete(f"/api/files/{theirs['id']}").status_code == 404
    assert client.patch(f"/api/files/{theirs['id']}", json={"name": "mine"}).status_code == 404


def test_room_for_each_account(monkeypatch):
    monkeypatch.setattr(user_files, "MAX_FILES", 1)
    assert put("a.data", factory_data()).status_code == 200
    assert "Delete some first" in put("b.data", factory_data(204)).json()["detail"]   # another file: the same one is reused
    monkeypatch.setattr(user_files, "MAX_FILES", 100)
    monkeypatch.setattr(user_files, "MAX_TOTAL", user_files.FACTORY_SIZE + 10)
    assert "more than" in put("b.data", factory_data(204)).json()["detail"]


def test_deleting_an_account_deletes_its_files():
    conn = repeater_db.get_connection()
    try:
        f = user_files.save(conn, 55555, "codeplug", "c.zip", b"PK")
        path = user_files.files_dir() / "55555"
        assert path.is_dir()
        user_files.delete_all(conn, 55555)
        assert not path.exists() and user_files.list_files(conn, 55555) == []
    finally:
        conn.close()
    assert f["name"] == "c.zip"


def generate(**changes):
    with patch("web.app._repeaters_in", return_value=REPEATERS):
        return client.post("/api/generate", json={**REQUEST, **changes})


def test_generated_codeplugs_are_kept_when_asked():
    assert "X-Kept-File" not in generate().headers
    assert client.get("/api/files").json()["files"] == []
    resp = generate(keep_copy=True)
    kept = client.get("/api/files").json()["files"]
    assert len(kept) == 1 and resp.headers["X-Kept-File"] == str(kept[0]["id"])
    assert kept[0]["kind"] == "codeplug" and kept[0]["name"].startswith("codeplug_KQ9I_")
    assert kept[0]["note"].startswith("Factory CPS: ")
    assert client.get(f"/api/files/{kept[0]['id']}").content == resp.content


def test_a_full_account_still_gets_its_download(monkeypatch):
    monkeypatch.setattr(user_files, "MAX_FILES", 0)
    resp = generate(keep_copy=True)
    assert resp.status_code == 200 and "Delete some first" in resp.headers["X-Kept-Error"]


def test_a_kept_wavex_project_can_be_the_base():
    w = put("radio.json", json.dumps(PROJECT).encode()).json()["saved"]
    resp = generate(firmware="wavex", wavex_project_file=w["id"])
    assert resp.status_code == 200, resp.text
    out = json.loads(zipfile.ZipFile(io.BytesIO(resp.content)).read("wavex_project.json"))
    assert out["identity"] == PROJECT["identity"] and out["records"] != PROJECT["records"]
    f = put("radio.data", factory_data()).json()["saved"]
    assert "not a WaveX project" in generate(firmware="wavex", wavex_project_file=f["id"]).json()["detail"]
    assert generate(firmware="wavex", wavex_project_file=999999).status_code == 404


def test_names_are_cleaned():
    assert user_files.clean_name("a/b\\c<d>.zip", "codeplug") == "c_d_.zip"
    assert user_files.clean_name("", "wavex") == "WaveX_project.json"
    assert user_files.clean_name("x" * 300, "factory").endswith(".data")
    assert len(user_files.clean_name("x" * 300, "factory")) == user_files.NAME_LEN
    assert users.ANONYMOUS == 0


def test_the_same_file_again_is_not_kept_twice():
    """Choosing the same WaveX project again (or uploading it again) gives back the kept one, not a copy."""
    data = json.dumps(PROJECT).encode()
    first = put("radio.json", data).json()
    assert first["already_kept"] is False
    again = put("radio (1).json", data).json()
    assert again["already_kept"] is True and again["saved"]["id"] == first["saved"]["id"]
    assert len(again["files"]) == 1
    changed = put("radio.json", json.dumps({**PROJECT, "saved": "later"}).encode()).json()
    assert changed["already_kept"] is False and len(changed["files"]) == 2
