import base64
import secrets
import struct
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

import boto3
import pytest
from botocore.exceptions import ClientError
from botocore.stub import Stubber
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from flask import Flask, Response, session
from moto import mock_aws

from yet_another_flask_session import kms
from yet_another_flask_session.kms import KMSCookieSessionInterface


@pytest.fixture
def clock(monkeypatch):
    clock = SimpleNamespace(wall=time.time(), monotonic=0.0)
    monkeypatch.setattr(kms, "time", SimpleNamespace(time=lambda: clock.wall, monotonic=lambda: clock.monotonic))
    return clock


@pytest.fixture
def key_service(monkeypatch):
    with mock_aws():
        client = boto3.client("kms", region_name="us-east-1", aws_access_key_id="test", aws_secret_access_key="test")
        key_id = client.create_key()["KeyMetadata"]["Arn"]
        calls = {"generate": [], "decrypt": []}

        def track(method, operation):
            def call(**kwargs):
                calls[operation].append(kwargs)
                return method(**kwargs)

            return call

        monkeypatch.setattr(client, "generate_data_key", track(client.generate_data_key, "generate"))
        monkeypatch.setattr(client, "decrypt", track(client.decrypt, "decrypt"))
        yield client, key_id, calls
        client.close()


def interface_for(key_service, **kwargs):
    client, key_id, _ = key_service
    options = {"key_id": key_id, "application_name": "test-app:development"}
    options.update(kwargs)
    return KMSCookieSessionInterface(client, **options)


def application(interface):
    app = Flask(__name__)
    app.testing = True
    app.session_interface = interface
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(hours=3)

    @app.get("/write")
    def write():
        session["count"] = session.get("count", 0) + 1
        session["private"] = "private-content"
        return str(session["count"])

    @app.get("/read")
    def read():
        return str(session.get("count", 0))

    @app.get("/permanent")
    def permanent():
        session.permanent = True
        session["count"] = 1
        return "ok"

    @app.get("/login")
    def login():
        session.clear()
        session["user_id"] = "authenticated"
        return "ok"

    @app.get("/user")
    def user():
        return session.get("user_id", "anonymous")

    @app.get("/rotate")
    def rotate():
        interface.regenerate(session)
        return "ok"

    @app.get("/clear")
    def clear():
        session.clear()
        return "ok"

    @app.get("/unused")
    def unused():
        return "ok"

    @app.get("/large")
    def large():
        session["value"] = "x" * 4000
        return "ok"

    return app


def cookie(client, name="session"):
    return client.get_cookie(name).value


def decode(value):
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def encode(value):
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def envelope(value):
    data = decode(value)
    version, created_at, _, expires_at, wrapped_size = struct.unpack_from("!BQQQH", data)
    assert version == 1
    end = struct.calcsize("!BQQQH") + wrapped_size
    return created_at, expires_at, data[struct.calcsize("!BQQQH") : end], data[end + 32 : end + 44]


def load(interface, app, value):
    request = app.request_class.from_values(headers={"Cookie": f"{interface.get_cookie_name(app)}={value}"})
    return interface.open_session(app, request)


def test_round_trip_no_secret_and_no_kms_on_cache_hit(key_service):
    interface = interface_for(key_service)
    app = application(interface)
    client = app.test_client()
    _, key_id, calls = key_service

    assert app.secret_key is None
    assert client.get("/unused").headers.get("Set-Cookie") is None
    assert client.get("/read").text == "0"
    assert calls == {"generate": [], "decrypt": []}

    first = client.get("/write")
    original = cookie(client)
    assert first.text == "1"
    assert "Cookie" in first.vary
    assert "Expires=" not in first.headers["Set-Cookie"]
    assert "private-content" not in original
    assert b"private-content" not in decode(original)
    assert len(calls["generate"]) == 1
    assert calls["generate"][0]["KeyId"] == key_id
    assert calls["generate"][0]["KeySpec"] == "AES_256"
    assert calls["generate"][0]["EncryptionContext"]["application"] == "test-app:development"

    response = client.get("/read")
    assert response.text == "1"
    assert "Cookie" in response.vary
    assert "Set-Cookie" not in response.headers
    assert client.get("/write").text == "2"
    second = cookie(client)
    assert envelope(original)[2] == envelope(second)[2]
    assert envelope(original)[3] != envelope(second)[3]
    assert len(calls["generate"]) == 1
    assert not calls["decrypt"]

    # A new instance with an empty cache can recover the key from the cookie.
    cold_app = application(interface_for(key_service))
    cold_client = cold_app.test_client()
    cold_client.set_cookie("session", second)
    assert cold_client.get("/read").text == "2"
    assert len(calls["decrypt"]) == 1
    assert calls["decrypt"][0]["KeyId"] == key_id
    assert calls["decrypt"][0]["EncryptionContext"] == calls["generate"][0]["EncryptionContext"]
    assert cold_client.get("/write").text == "3"
    assert cold_client.get("/read").text == "3"
    assert len(calls["decrypt"]) == 1
    assert len(calls["generate"]) == 1


def test_tagged_json_and_browser_settings(key_service):
    interface = interface_for(key_service)
    app = application(interface)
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
    response = client.get("/permanent", base_url="https://example.test")
    for setting in (
        "custom=",
        "Secure",
        "HttpOnly",
        "SameSite=Strict",
        "Domain=example.test",
        "Partitioned",
        "Expires=",
    ):
        assert setting in response.headers["Set-Cookie"]

    app.config["SESSION_REFRESH_EACH_REQUEST"] = False
    tagged = (b"data", UUID(int=1), datetime(2026, 1, 1, tzinfo=UTC))
    with client.session_transaction(base_url="https://example.test") as current:
        current["tagged"] = tagged
        current["nested"] = {"count": 1}
    with client.session_transaction(base_url="https://example.test") as current:
        assert current["tagged"] == tagged
        current["nested"]["count"] = 2
    with client.session_transaction(base_url="https://example.test") as current:
        assert current["nested"]["count"] == 1
        current["nested"]["count"] = 3
        current.modified = True
    with client.session_transaction(base_url="https://example.test") as current:
        assert current["nested"]["count"] == 3

    response = client.get("/clear", base_url="https://example.test")
    for setting in (
        "custom=",
        "Max-Age=0",
        "Secure",
        "HttpOnly",
        "SameSite=Strict",
        "Domain=example.test",
        "Partitioned",
    ):
        assert setting in response.headers["Set-Cookie"]
    assert client.get_cookie("custom", domain="example.test") is None


def test_permanent_refresh_uses_existing_key_and_refresh_can_be_disabled(key_service, clock):
    app = application(interface_for(key_service))
    client = app.test_client()
    client.get("/permanent")
    original = cookie(client)
    clock.wall += 20
    response = client.get("/read")
    refreshed = cookie(client)
    assert "Set-Cookie" in response.headers
    assert envelope(original)[2] == envelope(refreshed)[2]
    assert envelope(refreshed)[1] == envelope(original)[1] + 20
    assert len(key_service[2]["generate"]) == 1
    app.config["SESSION_REFRESH_EACH_REQUEST"] = False
    assert "Set-Cookie" not in client.get("/read").headers


def test_key_age_forces_rotation_without_extending_read_only_session(key_service, clock):
    app = application(interface_for(key_service, data_key_lifetime=timedelta(minutes=1)))
    client = app.test_client()
    client.get("/write")
    original = cookie(client)
    created, expiry, wrapped, _ = envelope(original)
    clock.wall += 61
    assert client.get("/read").text == "1"
    new_created, new_expiry, new_wrapped, _ = envelope(cookie(client))
    assert new_created >= created + 60
    assert new_wrapped != wrapped
    assert new_expiry == expiry
    assert len(key_service[2]["generate"]) == 2
    assert not key_service[2]["decrypt"]

    # Rotation cannot revoke a previously issued cookie.
    assert load(app.session_interface, app, original)["count"] == 1
    clock.wall = expiry
    assert client.get("/read").text == "0"
    assert "Set-Cookie" not in client.get("/read").headers
    assert len(key_service[2]["generate"]) == 2


def test_cache_ttl_is_not_sliding_and_not_session_expiry(key_service, clock):
    interface = interface_for(key_service, cache_lifetime=timedelta(seconds=10))
    app = application(interface)
    client = app.test_client()
    client.get("/write")
    clock.monotonic = 9
    assert client.get("/read").text == "1"
    assert not key_service[2]["decrypt"]
    clock.monotonic = 10
    assert client.get("/read").text == "1"
    assert len(key_service[2]["decrypt"]) == 1
    assert len(key_service[2]["generate"]) == 1
    clock.monotonic = 19
    assert client.get("/read").text == "1"
    assert len(key_service[2]["decrypt"]) == 1
    clock.monotonic = 20
    assert client.get("/read").text == "1"
    assert len(key_service[2]["decrypt"]) == 2


def test_cache_capacity_is_lru(key_service):
    app = application(interface_for(key_service, cache_capacity=2))
    first, second, third = [app.test_client() for _ in range(3)]
    first.get("/write")
    second.get("/write")
    first.get("/read")
    third.get("/write")
    assert first.get("/read").text == "1"
    assert not key_service[2]["decrypt"]
    assert second.get("/read").text == "1"
    assert len(key_service[2]["decrypt"]) == 1


def test_cache_can_be_disabled(key_service):
    app = application(interface_for(key_service, cache_capacity=0))
    client = app.test_client()
    client.get("/write")
    client.get("/read")
    client.get("/read")
    assert len(key_service[2]["generate"]) == 1
    assert len(key_service[2]["decrypt"]) == 2


@pytest.mark.parametrize("value", ["", "!", "AAAA=", "A" * 4094, "AAAA", "AA"])
def test_malformed_cookies_do_not_call_kms(key_service, value):
    app = application(interface_for(key_service))
    current = load(app.session_interface, app, value)
    assert current == {}
    assert key_service[2] == {"generate": [], "decrypt": []}


def test_authenticated_envelope_and_cache_poisoning(key_service):
    app = application(interface_for(key_service))
    client = app.test_client()
    client.get("/write")
    original = cookie(client)
    tampered = bytearray(decode(original))
    tampered[-1] ^= 1

    # A warm cache still authenticates every cookie.
    assert load(app.session_interface, app, encode(tampered)) == {}
    assert not key_service[2]["decrypt"]

    # A failed authentication on a cold cache must not cache the recovered key.
    cold = interface_for(key_service)
    assert load(cold, app, encode(tampered)) == {}
    assert len(key_service[2]["decrypt"]) == 1
    assert load(cold, app, original)["count"] == 1
    assert len(key_service[2]["decrypt"]) == 2

    # Extending the expiry (a cleartext field) invalidates the AEAD tag.
    extended = bytearray(decode(original))
    struct.pack_into("!Q", extended, 17, envelope(original)[1] - 600)
    assert load(cold, app, encode(extended)) == {}
    # The current, unmodified cookie still works.
    assert load(cold, app, original)["count"] == 1


def test_key_cannot_authenticate_unbounded_expiry_or_late_issuance(key_service, clock):
    interface = interface_for(key_service, data_key_lifetime=timedelta(minutes=1))
    app = application(interface)
    client = app.test_client()
    client.get("/write")
    encoded = decode(cookie(client))
    _, created, issued, expiry, wrapped_size = struct.unpack_from("!BQQQH", encoded)
    wrapped_end = struct.calcsize("!BQQQH") + wrapped_size
    salt_end = wrapped_end + 32
    nonce_end = salt_end + 12
    # Independently unwrap and decrypt the actual cookie using the documented
    # format. Simulate compromise of this data key, not the KMS key.
    plaintext = key_service[0].decrypt(
        KeyId=key_service[1],
        CiphertextBlob=encoded[struct.calcsize("!BQQQH") : wrapped_end],
        EncryptionContext=key_service[2]["generate"][0]["EncryptionContext"],
    )["Plaintext"]
    message_key = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=encoded[wrapped_end:salt_end],
        info=b"yet-another-flask-session.cookie.v1",
    ).derive(plaintext)
    cipher = AESGCM(message_key)
    original_data = cipher.decrypt(encoded[salt_end:nonce_end], encoded[nonce_end:], encoded[:salt_end] + b"session")
    assert b'"private":"private-content"' in original_data

    def forge(issue_time, expiry_time):
        header = (
            struct.pack("!BQQQH", 1, created, issue_time, expiry_time, wrapped_size)
            + encoded[struct.calcsize("!BQQQH") : wrapped_end]
        )
        # Independent fresh salt and nonce; a holder of the data key can
        # create a valid authentication tag for arbitrary contents.
        salt = secrets.token_bytes(32)
        nonce = secrets.token_bytes(12)
        derived = HKDF(
            algorithm=hashes.SHA256(), length=32, salt=salt, info=b"yet-another-flask-session.cookie.v1"
        ).derive(plaintext)
        ciphertext = AESGCM(derived).encrypt(nonce, b'{"user_id":"forged"}', header + salt + b"session")
        return encode(header + salt + nonce + ciphertext)

    assert load(interface, app, forge(issued, expiry + 86400)) == {}
    clock.wall += 61
    assert load(interface, app, forge(created + 60, expiry)) == {}
    # A compromised data key can still forge cookies within its permitted
    # validity bounds; rotation does not imply server-side revocation.
    assert load(interface, app, forge(issued, expiry))["user_id"] == "forged"


def test_cookie_name_and_application_are_bound(key_service):
    app = application(interface_for(key_service))
    client = app.test_client()
    client.get("/write")
    original = cookie(client)
    app.config["SESSION_COOKIE_NAME"] = "other"
    assert load(app.session_interface, app, original) == {}

    app.config["SESSION_COOKIE_NAME"] = "session"
    other = interface_for(key_service, application_name="another-application:production")
    assert load(other, app, original) == {}
    # A different KMS key cannot decrypt a cookie issued by the first.
    other_key = key_service[0].create_key()["KeyMetadata"]["Arn"]
    # Moto reports AccessDenied for a wrong key; AWS documents IncorrectKey.
    # Assert the configured key is passed and the documented invalid-key
    # response is treated as an invalid cookie rather than an outage.
    with Stubber(key_service[0]) as stubber:
        stubber.add_client_error(
            "decrypt",
            service_error_code="IncorrectKeyException",
            expected_params={
                "KeyId": other_key,
                "CiphertextBlob": envelope(original)[2],
                "EncryptionContext": key_service[2]["generate"][0]["EncryptionContext"],
            },
        )
        assert load(interface_for(key_service, key_id=other_key), app, original) == {}
        stubber.assert_no_pending_responses()


def test_key_age_header_and_version_are_validated(key_service, clock):
    app = application(interface_for(key_service))
    client = app.test_client()
    client.get("/write")
    original = cookie(client)
    changed = bytearray(decode(original))
    changed[0] = 99
    assert load(app.session_interface, app, encode(changed)) == {}
    assert not key_service[2]["decrypt"]

    changed = bytearray(decode(original))
    struct.pack_into("!Q", changed, 1, envelope(original)[0] - 1)
    assert load(app.session_interface, app, encode(changed)) == {}
    assert len(key_service[2]["decrypt"]) == 1

    clock.wall = envelope(original)[1]
    assert load(interface_for(key_service), app, original) == {}
    assert len(key_service[2]["decrypt"]) == 1


def test_clear_repopulate_and_explicit_rotation_use_new_key_but_do_not_revoke_copies(key_service):
    interface = interface_for(key_service)
    app = application(interface)
    attacker = app.test_client()
    attacker.get("/write")
    anonymous = cookie(attacker)
    victim = app.test_client()
    victim.set_cookie("session", anonymous)
    assert victim.get("/login").status_code == 200
    authenticated = cookie(victim)
    assert envelope(anonymous)[2] != envelope(authenticated)[2]
    assert attacker.get("/user").text == "anonymous"
    assert victim.get("/user").text == "authenticated"

    assert victim.get("/rotate").status_code == 200
    rotated = cookie(victim)
    assert envelope(authenticated)[2] != envelope(rotated)[2]
    assert victim.get("/user").text == "authenticated"
    assert victim.get("/clear").status_code == 200
    assert victim.get_cookie("session") is None

    # Stateless cookies cannot promise revocation even after explicit rotation.
    attacker.set_cookie("session", authenticated)
    assert attacker.get("/user").text == "authenticated"
    assert len(key_service[2]["generate"]) == 3


def test_expires_during_request_cannot_be_extended(key_service, clock):
    interface = interface_for(key_service)
    app = application(interface)
    client = app.test_client()
    client.get("/write")
    original = cookie(client)
    stale = load(interface, app, original)
    clock.wall = envelope(original)[1]
    stale["count"] = 2
    response = Response()
    with pytest.raises(RuntimeError, match="expired during the request"):
        interface.save_session(app, stale, response)
    assert "Set-Cookie" not in response.headers


def test_read_only_rotation_expiring_during_kms_preserves_response(key_service, clock, monkeypatch):
    interface = interface_for(key_service, data_key_lifetime=timedelta(minutes=1))
    app = application(interface)
    client = app.test_client()
    client.get("/write")
    clock.wall = envelope(cookie(client))[1] - 0.5
    generate = interface._generate_key

    def slow_generate(created_at):
        key = generate(created_at)
        clock.wall += 1
        return key

    monkeypatch.setattr(interface, "_generate_key", slow_generate)
    response = client.get("/read")
    assert response.status_code == 200
    assert response.text == "1"
    assert "Set-Cookie" not in response.headers


def test_kms_outages_are_not_anonymous_sessions(key_service, monkeypatch):
    interface = interface_for(key_service)
    app = application(interface)
    client = app.test_client()
    client.get("/write")
    original = cookie(client)
    cold = interface_for(key_service)

    def fail(**kwargs):
        raise ClientError({"Error": {"Code": "AccessDeniedException", "Message": "private"}}, "Decrypt")

    monkeypatch.setattr(key_service[0], "decrypt", fail)
    with pytest.raises(ClientError, match="AccessDeniedException"):
        load(cold, app, original)
    # An existing cache hit remains usable during the outage.
    assert load(interface, app, original)["count"] == 1


class SimulatedTimeout(BaseException):
    pass


def test_failed_save_is_not_retried_and_does_not_issue_cookie(key_service, monkeypatch):
    interface = interface_for(key_service)
    app = application(interface)
    current = interface.open_session(app, app.request_class.from_values())
    current["user"] = "authenticated"
    calls = 0
    interruption = SimulatedTimeout()

    def fail(**kwargs):
        nonlocal calls
        calls += 1
        raise interruption

    monkeypatch.setattr(key_service[0], "generate_data_key", fail)
    response = Response()
    with pytest.raises(SimulatedTimeout) as error:
        interface.save_session(app, current, response)
    assert error.value is interruption
    interface.save_session(app, current, response)
    assert calls == 1
    assert "Set-Cookie" not in response.headers


def test_oversized_session_does_not_issue_cookie(key_service):
    app = application(interface_for(key_service))
    client = app.test_client()
    app.testing = False
    response = client.get("/large")
    assert response.status_code == 500
    assert "Set-Cookie" not in response.headers
    assert not key_service[2]["generate"]

    # The encoded cookie and its attributes may exceed the configured limit
    # even when the plaintext fits.
    app.config["MAX_COOKIE_SIZE"] = 100
    response = client.get("/write")
    assert response.status_code == 500
    assert "Set-Cookie" not in response.headers


@pytest.mark.parametrize(
    "options",
    [
        {"key_id": ""},
        {"application_name": ""},
        {"data_key_lifetime": timedelta(0)},
        {"cache_lifetime": timedelta(0)},
        {"cache_capacity": -1},
    ],
)
def test_invalid_configuration(key_service, options):
    with pytest.raises(ValueError):
        interface_for(key_service, **options)
