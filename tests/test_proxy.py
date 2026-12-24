"""Signing in through Authentik in front of the app (CODEPLUGGER_AUTH=proxy or proxy+local)."""
import pytest
from fastapi.testclient import TestClient

from codeplug import auth, keys, repeater_db, users
from web.app import app

SECRET = "a-long-shared-secret-from-traefik-123"
PROXY = ("10.10.2.84", 40000)
PASSWORD = "correct horse battery"


@pytest.fixture(autouse=True)
def proxied(tmp_path, monkeypatch):
    monkeypatch.setattr(repeater_db.get_connection, "__defaults__", (tmp_path / "repeaters.db",))
    monkeypatch.setattr(keys, "KEYS_PATH", tmp_path / "keys.json")
    monkeypatch.setattr(keys, "SECRET_PATH", tmp_path / "secret.key")
    monkeypatch.setattr(auth, "_failures", {})
    monkeypatch.setattr(auth, "_N", 2 ** 4)
    monkeypatch.setenv("CODEPLUGGER_AUTH", "proxy")
    monkeypatch.setenv("CODEPLUGGER_TRUSTED_PROXIES", "10.10.2.84, 192.168.50.0/24")
    monkeypatch.setenv("CODEPLUGGER_PROXY_SECRET", SECRET)
    monkeypatch.setenv("CODEPLUGGER_LOGOUT_URL", "https://codeplugger.example/outpost.goauthentik.io/sign_out")


def via(username="alice", email="alice@example.org", uid="uid-alice", groups="", secret=SECRET, client=PROXY):
    """A browser whose requests come through Traefik after Authentik signed someone in."""
    headers = {"X-authentik-username": username, "X-authentik-email": email, "X-authentik-uid": uid,
               "X-authentik-groups": groups}
    if secret is not None:
        headers["X-CodePlugger-Proxy-Secret"] = secret
    return TestClient(app, client=client, headers=headers)


def me(c):
    r = c.get("/api/me")
    return r.json() if r.status_code == 200 else r.status_code


def accounts():
    conn = repeater_db.get_connection()
    rows = [(r["username"], r["email"], r["is_admin"], r["linked"]) for r in users.accounts(conn)]
    conn.close()
    return rows


def local_account(name, email="", admin=False):
    conn = repeater_db.get_connection()
    uid = users.create(conn, name, PASSWORD, admin, email)
    conn.close()
    return uid


@pytest.mark.parametrize("unset, value", [("CODEPLUGGER_TRUSTED_PROXIES", ""), ("CODEPLUGGER_PROXY_SECRET", "short"),
                                          ("CODEPLUGGER_TRUSTED_PROXIES", "not-an-address")])
def test_a_half_made_setup_is_refused(monkeypatch, unset, value):
    monkeypatch.setenv(unset, value)
    with pytest.raises(RuntimeError):
        users.mode()


def test_first_visit_makes_an_account_and_later_visits_reuse_it():
    c = via()
    first = me(c)
    assert (first["username"], first["is_admin"], first["linked"], first["has_password"]) == ("alice", False, True, False)
    assert first["password_sign_in"] is False
    assert me(via()) == first
    assert accounts() == [("alice", "alice@example.org", False, True)]
    assert "Your API keys" in c.get("/").text


@pytest.mark.parametrize("how", [
    dict(client=("10.10.2.99", 1)),            # straight to the app's port, not through Traefik
    dict(secret=None),                          # through something that doesn't add the secret
    dict(secret="a-long-shared-secret-from-traefik-12X"),
    dict(client=("testclient", 1)),
    dict(username=""),
])
def test_headers_are_trusted_only_from_the_proxy_with_its_secret(how):
    c = via(**how)
    assert me(c) == 401
    assert c.get("/api/keys").status_code == 401
    assert "Sign in" in c.get("/").text
    assert accounts() == []


def test_a_network_of_proxies_can_be_trusted():
    assert me(via(client=("192.168.50.7", 1)))["username"] == "alice"


def test_an_existing_account_is_linked_by_username_or_email_and_keeps_its_settings():
    kept = local_account("Adarack", admin=True)
    conn = repeater_db.get_connection()
    users.save_settings(conn, kept, {"dmr_id": 3104600})
    conn.close()
    found = me(via(username="adarack", email="someone@example.org", uid="uid-1"))  # usernames ignore case
    assert (found["id"], found["is_admin"], found["linked"]) == (kept, True, True)
    assert via(username="adarack", uid="uid-1").get("/api/settings").json()["dmr_id"] == 3104600
    assert accounts()[0] == ("Adarack", "someone@example.org", True, True)   # took Authentik's email

    by_mail = local_account("bob", email="Bob@Example.org")
    assert me(via(username="robert", email="bob@example.org", uid="uid-2"))["id"] == by_mail


def test_a_linked_account_is_not_taken_by_someone_else_with_the_same_name():
    first = me(via(username="alice", uid="uid-1"))["id"]
    other = me(via(username="alice", email="other@example.org", uid="uid-2"))
    assert other["id"] != first and other["username"] == "alice-2"
    assert me(via(username="renamed-in-authentik", uid="uid-1"))["id"] == first   # the link follows the Authentik id


def test_admin_group_members_become_admins_and_stay_until_an_admin_changes_it():
    assert me(via(groups="family|codeplugger-admins"))["is_admin"] is True
    assert me(via(groups="family"))["is_admin"] is True


def test_a_user_group_limits_who_gets_a_new_account(monkeypatch):
    monkeypatch.setenv("CODEPLUGGER_USER_GROUP", "codeplugger-users")
    outsider = via(groups="family")
    assert me(outsider) == 401
    assert outsider.get("/api/auth/proxy-status").json() == {"authentik_user": "alice"}
    assert me(via(username="bob", uid="uid-bob", groups="codeplugger-users"))["username"] == "bob"
    assert me(via(username="carol", uid="uid-carol", groups="codeplugger-admins"))["is_admin"] is True


def test_a_disabled_account_is_refused():
    admin = via(username="root", uid="uid-root", groups="codeplugger-admins")
    me(admin)
    alice = me(via())["id"]
    assert admin.patch(f"/api/users/{alice}", json={"disabled": True}).status_code == 200
    assert me(via()) == 401
    assert via().get("/api/auth/proxy-status").json() == {"authentik_user": "alice"}


def test_unlinking_lets_the_next_sign_in_link_again(monkeypatch):
    admin = via(username="root", uid="uid-root", groups="codeplugger-admins")
    me(admin)
    alice = me(via(uid="uid-old"))["id"]
    assert admin.patch(f"/api/users/{alice}", json={"unlink": True}).status_code == 200
    assert me(via(uid="uid-new"))["id"] == alice          # same username, new Authentik account


def test_proxy_only_has_no_password_form_and_signing_out_ends_authentiks_session():
    c = via()
    assert c.put("/api/auth/login", json={"username": "alice", "password": PASSWORD}).status_code == 409
    assert c.put("/api/auth/password", json={"current": "x", "new": PASSWORD}).status_code == 409
    assert c.get("/api/auth/status").json() == {"mode": "proxy", "signed_in": True, "needs_setup": False}
    assert c.put("/api/auth/logout").json()["logout_url"].endswith("/outpost.goauthentik.io/sign_out")


def test_proxy_and_local_together(monkeypatch):
    monkeypatch.setenv("CODEPLUGGER_AUTH", "proxy+local")
    local_account("dave")
    direct = TestClient(app, client=("10.10.2.15", 1))
    assert direct.get("/api/auth/status").json()["signed_in"] is False
    assert direct.put("/api/auth/login", json={"username": "dave", "password": PASSWORD}).status_code == 200
    assert me(direct)["username"] == "dave"
    spoofed = TestClient(app, client=("10.10.2.15", 1), headers={"X-authentik-username": "dave",
                                                                  "X-CodePlugger-Proxy-Secret": SECRET})
    assert me(spoofed) == 401                              # headers from outside the proxy count for nothing
    assert me(via(username="dave", uid="uid-dave"))["password_sign_in"] is True
