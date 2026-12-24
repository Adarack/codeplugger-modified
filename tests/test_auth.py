"""Signing in with the app's own form (CODEPLUGGER_AUTH=local), and managing accounts."""
import re

import pytest
from fastapi.testclient import TestClient

from codeplug import auth, keys, repeater_db, users
from web.app import app

PASSWORD = "correct horse battery"


@pytest.fixture(autouse=True)
def local(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(repeater_db.get_connection, "__defaults__", (tmp_path / "repeaters.db",))
    monkeypatch.setattr(keys, "KEYS_PATH", tmp_path / "keys.json")
    monkeypatch.setattr(keys, "SECRET_PATH", tmp_path / "secret.key")
    monkeypatch.setenv("CODEPLUGGER_AUTH", "local")
    monkeypatch.setattr(auth, "_failures", {})
    monkeypatch.setattr(auth, "_setup_code", "")
    monkeypatch.setattr(auth, "_N", 2 ** 4)  # fast hashes for tests
    yield


def browser():
    return TestClient(app)


def setup_code(capsys) -> str:
    return re.search(r"setup code: (\S+)", capsys.readouterr().out).group(1)


def set_up(capsys, name="admin", password=PASSWORD):
    c = browser()
    assert c.get("/api/auth/status").json() == {"mode": "local", "signed_in": False, "needs_setup": True}
    r = c.put("/api/auth/setup", json={"code": setup_code(capsys), "username": name, "password": password})
    assert r.status_code == 200, r.text
    return c


def signed_in(name, password=PASSWORD):
    c = browser()
    assert c.put("/api/auth/login", json={"username": name, "password": password}).status_code == 200
    return c


def test_only_the_sign_in_page_is_open_before_signing_in():
    c = browser()
    page = c.get("/")
    assert page.status_code == 200 and "Sign in" in page.text and "Your API keys" not in page.text
    assert c.get("/api/health").status_code == 200
    assert c.get("/static/signin.html").status_code == 200
    for method, path in (("GET", "/api/settings"), ("GET", "/api/keys"), ("GET", "/api/data"), ("GET", "/api/me"),
                         ("PUT", "/api/keys/radioid"), ("PUT", "/api/fetch/radioid"), ("GET", "/api/users")):
        r = c.request(method, path, json={})
        assert r.status_code == 401 and r.json()["detail"] == "Sign in first.", path


def test_first_admin_needs_the_code_from_the_log_and_keeps_the_owners_settings_and_keys(capsys):
    conn = repeater_db.get_connection()
    owner = users.owner_id(conn)                       # an install that ran without sign-in
    users.save_settings(conn, owner, {"dmr_id": 3100001})
    conn.close()
    users.current.set(owner)
    keys.save({"radioid": "owners-key"})
    users.current.set(None)

    c = browser()
    c.get("/api/auth/status")
    code = setup_code(capsys)
    bad = c.put("/api/auth/setup", json={"code": "nope", "username": "admin", "password": PASSWORD})
    assert bad.status_code == 403
    short = c.put("/api/auth/setup", json={"code": code, "username": "admin", "password": "short"})
    assert short.status_code == 400 and "10 characters" in short.json()["detail"]
    assert c.put("/api/auth/setup", json={"code": code, "username": "admin", "password": PASSWORD}).status_code == 200
    assert c.get("/api/me").json() == {"id": owner, "username": "admin", "is_admin": True, "auth": "local",
                                       "has_password": True, "linked": False, "password_sign_in": True}
    assert c.get("/api/settings").json()["dmr_id"] == 3100001
    assert c.get("/api/keys").json()["radioid"] == "saved"
    assert "Your API keys" in c.get("/").text
    again = browser().put("/api/auth/setup", json={"code": code, "username": "x", "password": PASSWORD})
    assert again.status_code == 403                    # the code works once
    assert browser().get("/api/auth/status").json()["needs_setup"] is False


def test_sign_in_and_out(capsys):
    set_up(capsys)
    c = browser()
    r = c.put("/api/auth/login", json={"username": "admin", "password": "wrong password"})
    assert r.status_code == 401
    r = c.put("/api/auth/login", json={"username": "ADMIN", "password": PASSWORD})   # names ignore case
    assert r.status_code == 200
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "secure" not in cookie
    token = c.cookies.get(auth.COOKIE)
    conn = repeater_db.get_connection()
    assert conn.execute("SELECT COUNT(*) FROM sessions WHERE token = ?", (token,)).fetchone()[0] == 0  # only a hash is kept
    conn.close()
    assert c.get("/api/me").json()["username"] == "admin"
    c.put("/api/auth/logout")
    assert c.get("/api/me").status_code == 401
    stolen = browser()
    stolen.cookies.set(auth.COOKIE, token)
    assert stolen.get("/api/me").status_code == 401     # the old token no longer works


def test_cookie_is_secure_behind_https(capsys):
    set_up(capsys)
    r = browser().put("/api/auth/login", json={"username": "admin", "password": PASSWORD},
                      headers={"X-Forwarded-Proto": "https"})
    assert "secure" in r.headers["set-cookie"].lower()


def test_repeated_failures_lock_that_name_for_a_while(capsys, monkeypatch):
    set_up(capsys)
    c = browser()
    for _ in range(auth.FAILS_PER_NAME):
        assert c.put("/api/auth/login", json={"username": "admin", "password": "wrong password"}).status_code == 401
    r = c.put("/api/auth/login", json={"username": "admin", "password": PASSWORD})
    assert r.status_code == 429 and "Try again in 15 min" in r.json()["detail"]
    future = auth.time.time() + auth.FAIL_WINDOW + 1
    monkeypatch.setattr(auth.time, "time", lambda: future)
    assert c.put("/api/auth/login", json={"username": "admin", "password": PASSWORD}).status_code == 200


def test_changes_from_another_website_are_refused(capsys):
    c = set_up(capsys)
    r = c.put("/api/settings", json={"dmr_id": 1}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    assert c.put("/api/settings", json={"dmr_id": 1}, headers={"Origin": "http://testserver"}).status_code == 200


def test_admins_add_users_who_have_their_own_settings_and_keys(capsys):
    admin = set_up(capsys)
    admin.put("/api/settings", json={"dmr_id": 3100001})
    admin.put("/api/keys/repeaterbook", json={"key": "rbuapp_admin"})
    r = admin.put("/api/users", json={"username": "alice", "password": "temporary pass", "email": "a@example.org"})
    assert r.status_code == 200
    assert [(u["username"], u["email"], u["is_admin"]) for u in r.json()["users"]] == [
        ("admin", "", True), ("alice", "a@example.org", False)]
    assert admin.put("/api/users", json={"username": "Alice", "password": "temporary pass"}).status_code == 400

    alice = signed_in("alice", "temporary pass")
    assert alice.get("/api/me").json()["is_admin"] is False
    assert alice.get("/api/settings").json()["dmr_id"] is None
    assert alice.get("/api/keys").json()["repeaterbook"] == ""
    assert "Your API keys" in alice.get("/").text
    for method, path in (("GET", "/api/users"), ("PUT", "/api/users"), ("PATCH", "/api/users/1"), ("DELETE", "/api/users/1")):
        assert alice.request(method, path, json={"username": "x", "password": PASSWORD}).status_code == 403, path


def test_there_is_always_an_active_admin(capsys):
    admin = set_up(capsys)
    me = admin.get("/api/me").json()["id"]
    for change in ({"is_admin": False}, {"disabled": True}):
        r = admin.patch(f"/api/users/{me}", json=change)
        assert r.status_code == 400 and "Ask another admin" in r.json()["detail"]
    assert admin.delete(f"/api/users/{me}").status_code == 400
    bob = admin.put("/api/users", json={"username": "bob", "password": PASSWORD, "is_admin": True}).json()["id"]
    assert signed_in("bob").patch(f"/api/users/{me}", json={"is_admin": False}).status_code == 200  # two admins: fine
    assert admin.get("/api/users").status_code == 403                                             # no longer an admin
    conn = repeater_db.get_connection()
    with pytest.raises(users.AccountError, match="last admin"):
        users.update(conn, bob, me, disabled=True)
    with pytest.raises(users.AccountError, match="last admin"):
        users.delete(conn, bob, me)
    conn.close()


def test_disabling_or_resetting_a_password_signs_out_everywhere(capsys):
    admin = set_up(capsys)
    uid = admin.put("/api/users", json={"username": "carol", "password": PASSWORD}).json()["id"]
    carol = signed_in("carol")
    assert admin.patch(f"/api/users/{uid}", json={"password": "a new temporary"}).status_code == 200
    assert carol.get("/api/me").status_code == 401
    carol = signed_in("carol", "a new temporary")
    admin.patch(f"/api/users/{uid}", json={"disabled": True})
    assert carol.get("/api/me").status_code == 401
    assert browser().put("/api/auth/login", json={"username": "carol", "password": "a new temporary"}).status_code == 401
    admin.patch(f"/api/users/{uid}", json={"disabled": False})
    assert signed_in("carol", "a new temporary").get("/api/me").status_code == 200


def test_deleting_an_account_removes_its_settings_and_keys_but_not_its_uploads(capsys):
    admin = set_up(capsys)
    uid = admin.put("/api/users", json={"username": "dave", "password": PASSWORD}).json()["id"]
    dave = signed_in("dave")
    dave.put("/api/keys/radioid", json={"key": "daves-key"})
    dave.put("/api/settings", json={"dmr_id": 3100009})
    assert admin.delete(f"/api/users/{uid}").status_code == 200
    assert dave.get("/api/me").status_code == 401
    conn = repeater_db.get_connection()
    for table in ("user_keys", "user_settings", "sessions"):
        assert conn.execute(f"SELECT COUNT(*) FROM {table} WHERE user_id = ?", (uid,)).fetchone()[0] == 0, table
    conn.close()


def test_changing_your_own_password_needs_the_current_one(capsys):
    me = set_up(capsys)
    other_device = signed_in("admin")
    r = me.put("/api/auth/password", json={"current": "wrong password", "new": "another password"})
    assert r.status_code == 400
    assert me.put("/api/auth/password", json={"current": PASSWORD, "new": "another password"}).status_code == 200
    assert me.get("/api/me").status_code == 200                 # this device stays signed in
    assert other_device.get("/api/me").status_code == 401       # others sign in again
    assert signed_in("admin", "another password")


def test_with_sign_in_off_there_are_no_accounts_to_manage(monkeypatch):
    monkeypatch.setenv("CODEPLUGGER_AUTH", "none")
    c = browser()
    assert c.get("/api/auth/status").json() == {"mode": "none", "signed_in": True, "needs_setup": False}
    assert c.get("/api/users").status_code == 409
    assert c.put("/api/auth/login", json={"username": "a", "password": "b"}).status_code == 409
    assert "Your API keys" in c.get("/").text


def test_passwords_are_salted_hashes():
    one, two = auth.hash_password(PASSWORD), auth.hash_password(PASSWORD)
    assert one != two and PASSWORD not in one and one.startswith("scrypt$")
    assert auth.check_password(PASSWORD, one) and not auth.check_password("wrong", one)
    assert not auth.check_password(PASSWORD, None) and not auth.check_password(PASSWORD, "garbage")
