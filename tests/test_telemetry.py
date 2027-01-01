import secrets
import subprocess
import sys
from collections import Counter

import pytest
from flask import Flask, Response, session
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.sampling import ALWAYS_ON
from opentelemetry.trace import NonRecordingSpan, NoOpTracerProvider, SpanContext, StatusCode, TraceFlags, use_span

from yet_another_flask_session import _telemetry

SCOPE = "yet_another_flask_session"
PRIVATE_KEY = "private-session-field"
PRIVATE_VALUE = "private-session-value"


@pytest.fixture
def telemetry(monkeypatch):
    exporter = InMemorySpanExporter()
    tracer_provider = TracerProvider(sampler=ALWAYS_ON, shutdown_on_exit=False)
    tracer_provider.add_span_processor(SimpleSpanProcessor(exporter))
    reader = InMemoryMetricReader()
    meter_provider = MeterProvider(metric_readers=[reader], shutdown_on_exit=False)
    monkeypatch.setattr(
        _telemetry,
        "_instruments",
        _telemetry._Instruments(tracer_provider.get_tracer(SCOPE), meter_provider.get_meter(SCOPE)),
    )
    yield exporter, reader, tracer_provider.get_tracer("application")
    tracer_provider.shutdown()
    meter_provider.shutdown()


@pytest.fixture
def app(interface):
    app = Flask(__name__)
    app.testing = True
    app.session_interface = interface

    @app.get("/write")
    def write():
        session.permanent = True
        session[PRIVATE_KEY] = PRIVATE_VALUE
        return "ok"

    @app.get("/read")
    def read():
        return session.get(PRIVATE_KEY, "missing")

    @app.get("/clear")
    def clear():
        session.clear()
        return "ok"

    @app.get("/rotate")
    def rotate():
        interface.regenerate(session)
        return "ok"

    @app.get("/login")
    def login():
        session.clear()
        session[PRIVATE_KEY] = PRIVATE_VALUE
        return "ok"

    @app.get("/bad-data")
    def bad_data():
        session["bad"] = object()
        return "ok"

    return app


def load(interface, app, identifier):
    request = app.request_class.from_values(headers={"Cookie": f"session={identifier}"})
    return interface.open_session(app, request)


def metrics(reader):
    data = reader.get_metrics_data()
    if data is None:
        return {}
    result = {}
    for resource in data.resource_metrics:
        for scope in resource.scope_metrics:
            assert scope.scope.name == SCOPE
            for metric in scope.metrics:
                result[metric.name] = metric
    return result


def total(reader, name):
    metric = metrics(reader).get(name)
    return sum(point.value for point in metric.data.data_points) if metric else 0


def duration_count(reader):
    metric = metrics(reader)["yet_another_flask_session.operation.duration"]
    assert metric.unit == "s"
    assert all(point.sum >= 0 for point in metric.data.data_points)
    return sum(point.count for point in metric.data.data_points)


def assert_safe_telemetry(exporter, reader, *sensitive_values):
    permitted = {
        "yet_another_flask_session.backend",
        "yet_another_flask_session.operation",
        "yet_another_flask_session.outcome",
        "error.type",
    }
    for span in exporter.get_finished_spans():
        if span.instrumentation_scope.name != SCOPE:
            continue
        assert set(span.attributes).issubset(permitted)
        assert span.events == ()
        assert span.status.description is None
        for value in sensitive_values:
            assert value not in span.to_json()
    for name, metric in metrics(reader).items():
        for point in metric.data.data_points:
            assert set(point.attributes).issubset(permitted)
            for value in sensitive_values:
                assert value not in repr(point.attributes), name


def test_session_lifecycle_spans_and_metrics(app, interface, telemetry, monkeypatch):
    exporter, reader, tracer = telemetry
    client = app.test_client()

    # No cookie means there is no operation to instrument.
    assert client.get("/read").text == "missing"
    assert exporter.get_finished_spans() == ()
    assert metrics(reader) == {}

    original_load = interface._load

    def load_with_child(key):
        with tracer.start_as_current_span("storage.load"):
            return original_load(key)

    monkeypatch.setattr(interface, "_load", load_with_child)
    with tracer.start_as_current_span("request") as request:
        assert client.get("/write").status_code == 200
        old = client.get_cookie("session").value
        assert client.get("/write").status_code == 200
        assert client.get("/read").text == PRIVATE_VALUE
        assert client.get("/rotate").status_code == 200
        new = client.get_cookie("session").value
        assert old != new
        assert client.get("/clear").status_code == 200

    spans = exporter.get_finished_spans()
    session_spans = [span for span in spans if span.instrumentation_scope.name == SCOPE]
    assert Counter(span.name for span in session_spans) == {
        "session.load": 4,
        "session.create": 2,
        "session.update": 1,
        "session.refresh": 1,
        "session.regenerate": 1,
        "session.clear": 1,
    }
    assert all(span.parent.span_id == request.get_span_context().span_id for span in session_spans)
    load_spans = {span.context.span_id for span in session_spans if span.name == "session.load"}
    assert all(span.parent.span_id in load_spans for span in spans if span.name == "storage.load")
    assert all(span.attributes["yet_another_flask_session.backend"] == interface._backend for span in session_spans)
    assert all(span.attributes["yet_another_flask_session.outcome"] == "success" for span in session_spans)
    # Older SDKs may omit histogram points on subsequent collections.
    assert duration_count(reader) == 10
    assert total(reader, "yet_another_flask_session.created") == 2
    assert total(reader, "yet_another_flask_session.identifiers.rotated") == 1
    assert total(reader, "yet_another_flask_session.cleared") == 1
    assert set(metrics(reader)) == {
        "yet_another_flask_session.created",
        "yet_another_flask_session.identifiers.rotated",
        "yet_another_flask_session.cleared",
        "yet_another_flask_session.operation.duration",
    }
    assert_safe_telemetry(
        exporter, reader, old, new, interface._key(old), interface._key(new), PRIVATE_KEY, PRIVATE_VALUE
    )


def test_unrecognised_identifiers(app, interface, telemetry, expire):
    exporter, reader, tracer = telemetry
    client = app.test_client()
    malformed = "malformed-private-cookie!"
    unknown = secrets.token_urlsafe(32)

    with tracer.start_as_current_span("request"):
        for identifier in (malformed, unknown):
            client.set_cookie("session", identifier)
            assert client.get("/read").text == "missing"
        client.delete_cookie("session")
        client.get("/write")
        expired = client.get_cookie("session").value
        expire(interface._key(expired))
        assert client.get("/read").text == "missing"
    spans = [span for span in exporter.get_finished_spans() if span.name == "session.load"]
    assert [span.attributes["yet_another_flask_session.outcome"] for span in spans] == [
        "invalid_identifier",
        "not_found",
        "not_found",
    ]
    assert all(span.status.status_code == StatusCode.UNSET for span in spans)
    assert total(reader, "yet_another_flask_session.identifiers.unrecognised") == 3
    assert total(reader, "yet_another_flask_session.backend.failures") == 0
    assert_safe_telemetry(exporter, reader, malformed, unknown, expired, interface._key(expired))


def test_load_without_active_trace_records_metrics_only(app, interface, telemetry, monkeypatch):
    exporter, reader, _ = telemetry
    client = app.test_client()
    client.get("/write")
    app.config["SESSION_REFRESH_EACH_REQUEST"] = False
    exporter.clear()
    assert client.get("/read").text == PRIVATE_VALUE

    client.set_cookie("session", "malformed")
    assert client.get("/read").text == "missing"
    assert exporter.get_finished_spans() == ()
    assert duration_count(reader) == 3
    assert total(reader, "yet_another_flask_session.identifiers.unrecognised") == 1

    client.set_cookie("session", secrets.token_urlsafe(32))

    def fail(*args):
        raise ConnectionError("backend unavailable")

    monkeypatch.setattr(interface, "_load", fail)
    with pytest.raises(ConnectionError, match="backend unavailable"):
        client.get("/read")
    assert exporter.get_finished_spans() == ()
    points = metrics(reader)["yet_another_flask_session.operation.duration"].data.data_points
    assert any(
        point.attributes["yet_another_flask_session.operation"] == "load"
        and point.attributes["error.type"] == "backend_error"
        and point.count == 1
        for point in points
        if "error.type" in point.attributes
    )
    assert total(reader, "yet_another_flask_session.backend.failures") == 1


def test_valid_nonrecording_parent_is_preserved(app, telemetry):
    exporter, _, _ = telemetry
    client = app.test_client()
    client.get("/write")
    app.config["SESSION_REFRESH_EACH_REQUEST"] = False
    exporter.clear()

    # An always-on test sampler records the child of this valid, non-recording
    # parent. The library must not treat a non-recording parent as absent.
    parent = SpanContext(trace_id=1, span_id=2, is_remote=True, trace_flags=TraceFlags(0))
    with use_span(NonRecordingSpan(parent)):
        assert client.get("/read").text == PRIVATE_VALUE
    [span] = exporter.get_finished_spans()
    assert span.name == "session.load"
    assert span.parent == parent
    assert span.context.trace_id == parent.trace_id


def test_rejected_writes_and_idempotent_clear(app, interface, telemetry):
    exporter, reader, _ = telemetry
    client = app.test_client()
    client.get("/write")
    identifier = client.get_cookie("session").value
    stale_update, stale_refresh, stale_rotate, stale_clear = (load(interface, app, identifier) for _ in range(4))
    stale_update[PRIVATE_KEY] = "updated"
    stale_clear.clear()
    client.get("/clear")

    with pytest.raises(RuntimeError, match="expired or was revoked"):
        interface.save_session(app, stale_update, Response())
    response = Response()
    interface.save_session(app, stale_refresh, response)
    assert "Set-Cookie" not in response.headers
    with pytest.raises(RuntimeError, match="Could not confirm revocation"):
        interface.regenerate(stale_rotate)
    interface.save_session(app, stale_clear, Response())

    rejections = [
        span
        for span in exporter.get_finished_spans()
        if span.attributes["yet_another_flask_session.outcome"] == "rejected"
    ]
    assert {span.name: span.status.status_code for span in rejections} == {
        "session.update": StatusCode.ERROR,
        "session.refresh": StatusCode.UNSET,
        "session.regenerate": StatusCode.ERROR,
    }
    assert total(reader, "yet_another_flask_session.concurrent_writes.rejected") == 3
    assert total(reader, "yet_another_flask_session.cleared") == 1
    assert total(reader, "yet_another_flask_session.backend.failures") == 0
    assert total(reader, "yet_another_flask_session.identifiers.rotated") == 0
    assert interface._load(interface._key(identifier)) is None


@pytest.mark.parametrize(
    ("operation", "method", "route"),
    [
        ("load", "_load", "/read"),
        ("create", "_create", "/write"),
        ("update", "_update", "/write"),
        ("refresh", "_refresh", "/read"),
        ("clear", "_delete", "/clear"),
        ("regenerate", "_delete", "/rotate"),
    ],
)
def test_backend_failures_are_sanitised(app, interface, telemetry, monkeypatch, operation, method, route):
    exporter, reader, tracer = telemetry
    client = app.test_client()
    identifier = secrets.token_urlsafe(32)
    if operation != "create":
        client.get("/write")
        identifier = client.get_cookie("session").value
    storage_key = interface._key(identifier)
    sensitive_message = f"backend private credentials {identifier} {storage_key} {PRIVATE_KEY} {PRIVATE_VALUE}"

    def fail(*args):
        raise ConnectionError(sensitive_message)

    monkeypatch.setattr(interface, method, fail)
    with tracer.start_as_current_span("request"):
        with pytest.raises(ConnectionError, match="backend private credentials"):
            client.get(route)
    failed = [span for span in exporter.get_finished_spans() if span.status.status_code == StatusCode.ERROR]
    assert len(failed) == 1
    assert failed[0].name == f"session.{operation}"
    assert failed[0].attributes["error.type"] == "backend_error"
    assert total(reader, "yet_another_flask_session.backend.failures") == 1
    assert total(reader, "yet_another_flask_session.concurrent_writes.rejected") == 0
    assert_safe_telemetry(exporter, reader, identifier, storage_key, sensitive_message, PRIVATE_KEY, PRIVATE_VALUE)


def test_serialisation_failure_is_not_backend_failure(app, telemetry):
    exporter, reader, _ = telemetry
    with pytest.raises(TypeError):
        app.test_client().get("/bad-data")
    [span] = exporter.get_finished_spans()
    assert span.name == "session.create"
    assert span.attributes["yet_another_flask_session.outcome"] == "error"
    assert span.status.status_code == StatusCode.ERROR
    assert total(reader, "yet_another_flask_session.backend.failures") == 0
    assert total(reader, "yet_another_flask_session.created") == 0
    assert_safe_telemetry(exporter, reader)


class SimulatedTimeout(BaseException):
    """Represent a timeout inherited directly from BaseException."""


@pytest.mark.parametrize("rotate", [False, True])
def test_interrupted_creation_is_not_counted_as_success(app, interface, telemetry, monkeypatch, rotate):
    exporter, reader, _ = telemetry
    client = app.test_client()
    if rotate:
        client.get("/write")
    interruption = SimulatedTimeout("private timeout details")

    def interrupt(*args):
        raise interruption

    monkeypatch.setattr(interface, "_create", interrupt)
    with pytest.raises(SimulatedTimeout) as failure:
        client.get("/login" if rotate else "/write")
    assert failure.value is interruption
    failed = [span for span in exporter.get_finished_spans() if span.name == "session.create"][-1]
    assert failed.status.status_code == StatusCode.ERROR
    assert failed.attributes["yet_another_flask_session.outcome"] == "backend_error"
    assert total(reader, "yet_another_flask_session.created") == int(rotate)
    assert total(reader, "yet_another_flask_session.identifiers.rotated") == 0
    assert total(reader, "yet_another_flask_session.backend.failures") == 1
    assert_safe_telemetry(exporter, reader, "private timeout details")


def test_interruption_outside_backend_is_not_backend_failure(app, interface, telemetry, monkeypatch):
    exporter, reader, _ = telemetry
    interruption = SimulatedTimeout("private interruption details")

    def interrupt(*args):
        raise interruption

    monkeypatch.setattr(type(interface._serializer), "dumps", interrupt)
    with pytest.raises(SimulatedTimeout) as failure:
        app.test_client().get("/write")
    assert failure.value is interruption
    [span] = exporter.get_finished_spans()
    assert span.status.status_code == StatusCode.ERROR
    assert span.attributes["yet_another_flask_session.outcome"] == "error"
    assert total(reader, "yet_another_flask_session.created") == 0
    assert total(reader, "yet_another_flask_session.backend.failures") == 0
    assert_safe_telemetry(exporter, reader, "private interruption details")


def test_create_retry_and_automatic_rotation(app, interface, telemetry, monkeypatch):
    exporter, reader, _ = telemetry
    client = app.test_client()
    client.get("/write")
    create = interface._create
    attempts = []

    def uncertain_create(key, data, lifetime):
        attempts.append(key)
        assert create(key, data, lifetime)
        return len(attempts) > 1

    monkeypatch.setattr(interface, "_create", uncertain_create)
    client.get("/login")
    assert len(attempts) == 2
    assert total(reader, "yet_another_flask_session.identifiers.rotated") == 1
    assert total(reader, "yet_another_flask_session.created") == 2
    assert total(reader, "yet_another_flask_session.concurrent_writes.rejected") == 0

    monkeypatch.setattr(interface, "_create", lambda *args: False)
    with pytest.raises(RuntimeError, match="Could not confirm creation"):
        client.get("/login")
    assert total(reader, "yet_another_flask_session.identifiers.rotated") == 1
    assert total(reader, "yet_another_flask_session.created") == 2
    assert total(reader, "yet_another_flask_session.backend.failures") == 0
    assert total(reader, "yet_another_flask_session.concurrent_writes.rejected") == 0
    assert exporter.get_finished_spans()[-1].attributes["yet_another_flask_session.outcome"] == "unconfirmed"


def test_metrics_do_not_depend_on_recorded_spans(app, telemetry, monkeypatch):
    exporter, reader, _ = telemetry
    monkeypatch.setattr(_telemetry._instruments, "tracer", NoOpTracerProvider().get_tracer(SCOPE))
    assert app.test_client().get("/write").status_code == 200
    assert exporter.get_finished_spans() == ()
    assert duration_count(reader) == 1
    assert total(reader, "yet_another_flask_session.created") == 1


def test_providers_configured_after_import():
    # Global provider configuration is one-shot: use a separate process.
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
from flask import Flask, Response
from fakeredis import FakeRedis
from yet_another_flask_session.redis import RedisSessionInterface

interface = RedisSessionInterface(FakeRedis())
app = Flask(__name__)

from opentelemetry import metrics, trace
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.sampling import ALWAYS_ON

exporter = InMemorySpanExporter()
provider = TracerProvider(sampler=ALWAYS_ON)
provider.add_span_processor(SimpleSpanProcessor(exporter))
trace.set_tracer_provider(provider)

reader = InMemoryMetricReader()
metrics.set_meter_provider(MeterProvider(metric_readers=[reader]))

session = interface.open_session(app, app.request_class.from_values())
session["value"] = "stored"
interface.save_session(app, session, Response())
assert [span.name for span in exporter.get_finished_spans()] == ["session.create"]
data = reader.get_metrics_data()
names = {metric.name for resource in data.resource_metrics
         for scope in resource.scope_metrics for metric in scope.metrics}
assert names == {"yet_another_flask_session.created", "yet_another_flask_session.operation.duration"}
""",
        ],
        check=True,
    )


def test_instrumentation_initialisation_failure_does_not_break_import():
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import logging
from opentelemetry import metrics

logging.basicConfig(level=logging.WARNING)

def broken_provider(*args, **kwargs):
    raise TypeError("private provider configuration")

metrics.get_meter = broken_provider

from flask import Flask, Response
from fakeredis import FakeRedis
from yet_another_flask_session import _telemetry
from yet_another_flask_session.redis import RedisSessionInterface
from yet_another_flask_session.dynamodb import DynamoDBSessionInterface

assert _telemetry._instruments is None
interface = RedisSessionInterface(FakeRedis())
app = Flask(__name__)
current = interface.open_session(app, app.request_class.from_values())
current["value"] = "stored"
interface.save_session(app, current, Response())
assert current._sid is not None
""",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert result.stderr.count("telemetry is disabled") == 1
    assert "private provider configuration" not in result.stderr
    assert "Traceback" not in result.stderr


def test_kms_cookie_telemetry(telemetry, monkeypatch):
    import boto3
    from moto import mock_aws

    from yet_another_flask_session.kms import KMSCookieSessionInterface

    exporter, reader, tracer = telemetry
    with mock_aws():
        key_service = boto3.client(
            "kms", region_name="us-east-1", aws_access_key_id="test", aws_secret_access_key="test"
        )
        key_id = key_service.create_key()["KeyMetadata"]["Arn"]
        interface = KMSCookieSessionInterface(
            key_service, key_id=key_id, application_name="private-application-namespace"
        )
        app = Flask(__name__)
        app.testing = True
        app.session_interface = interface

        @app.get("/write")
        def write():
            session[PRIVATE_KEY] = PRIVATE_VALUE
            return "ok"

        @app.get("/rotate")
        def rotate():
            interface.regenerate(session)
            return "ok"

        @app.get("/clear")
        def clear():
            session.clear()
            return "ok"

        @app.get("/read")
        def read():
            return session.get(PRIVATE_KEY, "missing")

        client = app.test_client()
        assert client.get("/write").status_code == 200
        old = client.get_cookie("session").value
        with tracer.start_as_current_span("application.request"):
            assert client.get("/read").text == PRIVATE_VALUE
            assert client.get("/rotate").status_code == 200
            rotated = client.get_cookie("session").value
            assert client.get("/clear").status_code == 200
            client.set_cookie("session", "invalid-cookie")
            assert client.get("/read").text == "missing"

        def fail(**kwargs):
            raise ConnectionError("private backend error")

        monkeypatch.setattr(key_service, "generate_data_key", fail)
        with pytest.raises(ConnectionError):
            client.get("/write")

        observed = [span for span in exporter.get_finished_spans() if span.instrumentation_scope.name == SCOPE]
        assert Counter(span.name for span in observed) == {
            "session.create": 2,
            "session.load": 4,
            "session.regenerate": 1,
            "session.clear": 1,
        }
        assert all(span.attributes["yet_another_flask_session.backend"] == "kms" for span in observed)
        assert any(span.attributes["yet_another_flask_session.outcome"] == "invalid_cookie" for span in observed)
        failed = observed[-1]
        assert failed.status.status_code == StatusCode.ERROR
        assert failed.attributes["yet_another_flask_session.outcome"] == "backend_error"

        # There are no server-side session records to create, delete or
        # rotate. KMS provides duration, outcome and backend failure metrics.
        recorded = metrics(reader)
        assert set(recorded) == {
            "yet_another_flask_session.operation.duration",
            "yet_another_flask_session.backend.failures",
        }
        assert (
            sum(point.count for point in recorded["yet_another_flask_session.operation.duration"].data.data_points) == 9
        )
        assert total(reader, "yet_another_flask_session.backend.failures") == 1
        assert_safe_telemetry(
            exporter,
            reader,
            old,
            rotated,
            key_id,
            "private-application-namespace",
            PRIVATE_KEY,
            PRIVATE_VALUE,
            "private backend error",
        )
        key_service.close()
