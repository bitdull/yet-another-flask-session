import base64
import hashlib
import re
import time
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from flask import Flask, Response, session


@pytest.fixture
def app(interface):
    app = Flask(__name__)
    app.testing = True
    app.config.update(PERMANENT_SESSION_LIFETIME=timedelta(minutes=10))
    app.session_interface = interface

    @app.get("/set")
    def set_value():
        session["value"] = "stored"
        return "ok"

    @app.get("/get")
    def get_value():
        return session.get("value", "missing")

    @app.get("/permanent")
    def permanent():
        session.permanent = True
        session["value"] = "stored"
        return "ok"

    @app.get("/clear")
    def clear():
        session.clear()
        return "ok"

    @app.get("/rotate")
    def rotate():
        interface.regenerate(session)
        return "ok"

    @app.get("/unused")
    def unused():
        return "ok"

    return app


def cookie(client):
    return client.get_cookie("session").value


def key(interface, sid):
    return interface._key(sid)


def load(interface, app, sid):
    request = app.request_class.from_values(headers={"Cookie": f"session={sid}"})
    return interface.open_session(app, request)


def test_no_cookie_no_storage_access(app, interface, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("unexpected storage operation")

    for method in ("_load", "_create", "_update", "_refresh", "_delete"):
        monkeypatch.setattr(interface, method, unexpected)
    client = app.test_client()
    response = client.get("/unused")
    assert "Set-Cookie" not in response.headers
    assert "Cookie" not in response.vary
    response = client.get("/get")
    assert response.text == "missing"
    assert "Cookie" in response.vary
    assert "Set-Cookie" not in response.headers


def test_session_round_trip_and_hash(app, interface, raw_record):
    client = app.test_client()
    response = client.get("/set")
    sid = cookie(client)
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", sid)
    assert "stored" not in sid
    assert "Expires=" not in response.headers["Set-Cookie"]
    actual_key = key(interface, sid)
    digest = base64.urlsafe_b64encode(hashlib.sha256(sid.encode("ascii")).digest()).decode("ascii").rstrip("=")
    assert actual_key.endswith(digest)
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", digest)
    assert sid not in actual_key
    assert raw_record(actual_key) == b'{"value":"stored"}'
    response = client.get("/get")
    assert response.text == "stored"
    assert "Cookie" in response.vary
    assert "Set-Cookie" not in response.headers


@pytest.mark.parametrize("sid", ["bad!", "A" * 43])
def test_unrecognised_id_not_adopted(app, interface, sid):
    client = app.test_client()
    client.set_cookie("session", sid)
    assert client.get("/get").text == "missing"
    assert client.get("/set").status_code == 200
    assert cookie(client) != sid
    assert interface._load(key(interface, sid)) is None


def test_permanent_refresh_and_disabled_refresh(app, interface, monkeypatch):
    client = app.test_client()
    response = client.get("/permanent")
    sid = cookie(client)
    assert "Expires=" in response.headers["Set-Cookie"]
    refresh = interface._refresh
    refreshed = []

    def record_refresh(key, expires_at):
        refreshed.append((key, expires_at))
        return refresh(key, expires_at)

    monkeypatch.setattr(interface, "_refresh", record_refresh)
    response = client.get("/unused")
    assert cookie(client) == sid
    assert "Set-Cookie" in response.headers
    assert len(refreshed) == 1
    assert int(time.time()) < refreshed[0][1] <= int(time.time()) + 601
    app.config["SESSION_REFRESH_EACH_REQUEST"] = False
    response = client.get("/unused")
    assert "Set-Cookie" not in response.headers
    assert len(refreshed) == 1


def test_cookie_settings(app):
    app.config.update(
        SESSION_COOKIE_NAME="custom",
        SESSION_COOKIE_SECURE=True,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",
        SESSION_COOKIE_DOMAIN="example.test",
        SESSION_COOKIE_PATH="/",
        SESSION_COOKIE_PARTITIONED=True,
    )
    client = app.test_client()
    response = client.get("/set", base_url="https://example.test")
    header = response.headers["Set-Cookie"]
    for text in ("custom=", "Secure", "HttpOnly", "SameSite=Strict", "Domain=example.test", "Path=/", "Partitioned"):
        assert text in header
    response = client.get("/clear", base_url="https://example.test")
    header = response.headers["Set-Cookie"]
    for text in ("custom=", "Max-Age=0", "Secure", "HttpOnly", "SameSite=Strict", "Partitioned"):
        assert text in header


def test_tagged_json_and_modification_tracking(app):
    client = app.test_client()
    tagged = (b"bytes", UUID(int=42), datetime(2026, 1, 1, tzinfo=UTC))
    with client.session_transaction() as s:
        s["tagged"] = tagged
        s["nested"] = {"count": 1}
    with client.session_transaction() as s:
        assert s["tagged"] == tagged
        s["nested"]["count"] = 2
    with client.session_transaction() as s:
        assert s["nested"]["count"] == 1
        s["nested"]["count"] = 3
        s.modified = True
    with client.session_transaction() as s:
        assert s["nested"]["count"] == 3


def test_logout_invalidates_old_identifier(app, interface):
    client = app.test_client()
    client.get("/set")
    old = cookie(client)
    response = client.get("/clear")
    assert "Max-Age=0" in response.headers["Set-Cookie"]
    assert client.get_cookie("session") is None
    assert interface._load(key(interface, old)) is None
    attacker = app.test_client()
    attacker.set_cookie("session", old)
    assert attacker.get("/get").text == "missing"


def test_regenerate_preserves_data_and_revokes_old_id(app, interface):
    client = app.test_client()
    client.get("/set")
    old = cookie(client)
    assert client.get("/rotate").status_code == 200
    new = cookie(client)
    assert new != old
    assert client.get("/get").text == "stored"
    assert interface._load(key(interface, old)) is None


def test_expiry_enforced_for_browser_session(app, interface, expire):
    client = app.test_client()
    client.get("/set")
    old = cookie(client)
    expire(key(interface, old))
    assert client.get("/get").text == "missing"
    client.get("/set")
    assert cookie(client) != old


@pytest.mark.parametrize("revoke", ["delete", "expire", "rotate"])
def test_stale_modified_request_cannot_resurrect(app, interface, expire, revoke):
    client = app.test_client()
    client.get("/set")
    sid = cookie(client)
    stale = load(interface, app, sid)
    stale["value"] = "stale"
    if revoke == "expire":
        expire(key(interface, sid))
    else:
        client.get("/rotate" if revoke == "rotate" else "/clear")
    response = Response()
    with pytest.raises(RuntimeError, match="expired or was revoked"):
        interface.save_session(app, stale, response)
    assert "Set-Cookie" not in response.headers
    assert interface._load(key(interface, sid)) is None


def test_unmodified_refresh_does_not_overwrite_newer_data(app, interface):
    client = app.test_client()
    client.get("/permanent")
    sid = cookie(client)
    stale = load(interface, app, sid)
    newer = load(interface, app, sid)
    newer["value"] = "newer"
    interface.save_session(app, newer, Response())
    assert not stale.modified
    interface.save_session(app, stale, Response())
    assert load(interface, app, sid)["value"] == "newer"


def test_stale_refresh_cannot_resurrect(app, interface):
    client = app.test_client()
    client.get("/permanent")
    sid = cookie(client)
    stale = load(interface, app, sid)
    client.get("/clear")
    with pytest.raises(RuntimeError, match="expired or was revoked"):
        interface.save_session(app, stale, Response())
    assert interface._load(key(interface, sid)) is None


def test_stale_rotation_cannot_restore_session(app, interface):
    client = app.test_client()
    client.get("/set")
    sid = cookie(client)
    stale = load(interface, app, sid)
    stale["value"] = "authenticated"
    client.get("/clear")
    with pytest.raises(RuntimeError, match="expired or was revoked"):
        interface.regenerate(stale)
    response = Response()
    interface.save_session(app, stale, response)
    assert "Set-Cookie" not in response.headers
    assert interface._load(key(interface, sid)) is None


def test_backend_read_failure_is_not_anonymous_session(app, interface, monkeypatch):
    client = app.test_client()
    client.get("/set")

    def fail(*args, **kwargs):
        raise ConnectionError("backend unavailable")

    monkeypatch.setattr(interface, "_load", fail)
    with pytest.raises(ConnectionError):
        client.get("/get")


def test_backend_write_failure_is_not_retried_on_error_response(app, interface, monkeypatch):
    calls = 0

    def fail(*args, **kwargs):
        nonlocal calls
        calls += 1
        raise ConnectionError("backend unavailable")

    app.testing = False
    monkeypatch.setattr(interface, "_create", fail)
    response = app.test_client().get("/set")
    assert response.status_code == 500
    assert calls == 1
    assert "Set-Cookie" not in response.headers


def test_corrupt_session_fails_closed(app, interface):
    client = app.test_client()
    client.get("/set")
    sid = cookie(client)
    interface._update(key(interface, sid), b"not json", int(time.time()) + 60)
    with pytest.raises(ValueError, match="Invalid stored session"):
        client.get("/get")


def test_store_has_expiry_for_nonpermanent_cookie(app, interface, remaining_lifetime):
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(seconds=45)
    client = app.test_client()
    client.get("/set")
    assert 40 <= remaining_lifetime(key(interface, cookie(client))) <= 46


def test_new_session_can_be_regenerated(app, interface):
    client = app.test_client()
    with client.session_transaction() as s:
        s["value"] = "new"
        interface.regenerate(s)
    assert client.get("/get").text == "new"


def test_backend_read_failure_returns_500_without_cookie(app, interface, monkeypatch):
    client = app.test_client()
    client.get("/set")
    app.testing = False

    def fail(*args, **kwargs):
        raise ConnectionError("backend unavailable")

    monkeypatch.setattr(interface, "_load", fail)
    response = client.get("/get")
    assert response.status_code == 500
    assert "Set-Cookie" not in response.headers


def test_failed_rotation_cannot_write_authenticated_data_to_old_id(app, interface, monkeypatch):
    client = app.test_client()
    client.get("/set")
    sid = cookie(client)
    s = load(interface, app, sid)
    s["value"] = "authenticated"

    def fail(*args, **kwargs):
        raise ConnectionError("backend unavailable")

    monkeypatch.setattr(interface, "_delete", fail)
    with pytest.raises(ConnectionError):
        interface.regenerate(s)
    response = Response()
    interface.save_session(app, s, response)
    assert "Set-Cookie" not in response.headers
    assert load(interface, app, sid)["value"] == "stored"


def test_digest_encoding_known_vector(interface):
    # SHA-256 of 43 ASCII zeros, independently encoded as unpadded Base64url.
    assert interface._key("0" * 43) == interface._key_prefix + "uRiyKhWB_t05BYBl8A5qrTW9Vh8gJXFRExod3NIYA94"
