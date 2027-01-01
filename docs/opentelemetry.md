# OpenTelemetry

Yet Another Flask Session can emit spans and metrics for its session operations.
This complements Flask, Redis and botocore instrumentation: those libraries
describe their own operations, whereas this library knows why a session record
is being loaded, written or revoked.

## Installation and setup

Install the `opentelemetry` extra alongside your chosen storage backend:

```shell
pip install 'yet-another-flask-session[redis,opentelemetry]'
```

Or, for DynamoDB:

```shell
pip install 'yet-another-flask-session[dynamodb,opentelemetry]'
```

The extra installs only `opentelemetry-api` (version 1.20.0 or later). If a
compatible API is already installed by another dependency, instrumentation
is available automatically. Without the API, there is no tracing or metrics
collection. Without configured OpenTelemetry providers, API calls do not
emit telemetry. If instrumentation cannot be initialised, it is disabled
with a warning (without exception details), rather than preventing the
application from starting.

Configure tracing and metrics in your application as described in the
[OpenTelemetry Python documentation](https://opentelemetry.io/docs/languages/python/instrumentation/).
The session library uses the global tracer and meter providers, with
instrumentation scope `yet_another_flask_session`. It does not initialise an SDK,
configure exporters, choose sampling or send telemetry itself. No session
interface configuration changes are needed.

## Tracing

| Span | Operation |
| --- | --- |
| `session.load` | Validate a supplied session identifier and load the existing record. |
| `session.create` | Create a new session record, including its bounded creation retry. |
| `session.update` | Persist modified session contents. |
| `session.refresh` | Refresh the lifetime without replacing session contents. |
| `session.clear` | Delete the previous record when a session is emptied. |
| `session.regenerate` | Revoke an existing identifier in preparation for rotation. |

Rotation includes a `session.regenerate` span for revoking the old
identifier, and a subsequent `session.create` span if replacement data is
persisted. This applies to explicit regeneration and clearing followed by
repopulation. Requests without a supplied identifier do not produce a load
span. Operations requiring no storage or identifier validation are not
instrumented.

Session spans are internal spans under the currently active trace context;
when Redis or botocore instrumentation is configured, storage spans can
appear beneath them. The standard OpenTelemetry `FlaskInstrumentor`
starts its request span in a before-request handler, after Flask has
opened the session. Without an already active trace context, the library
records load metrics but omits the load span rather than creating a
separate one-span trace. A valid active parent is respected even when
it is not recording; sampling remains the application's decision.

For a trace that covers the entire request, including session loading,
the application can use WSGI-level instrumentation instead of
`FlaskInstrumentor`. Install `opentelemetry-instrumentation-wsgi` in the
application and, after setting up its providers, wrap the Flask WSGI
application:

```python
from opentelemetry.instrumentation.wsgi import OpenTelemetryMiddleware

app.wsgi_app = OpenTelemetryMiddleware(app.wsgi_app)
```

This establishes the request context before Flask opens the session.
WSGI middleware does not provide Flask-specific route information in
the same way as Flask instrumentation. If an outer tracing middleware
already establishes the request context, an additional wrapper is not
needed. Yet Another Flask Session does not extract or modify incoming
trace context itself.

For the [KMS cookie interface](kms.md), the same operation span names
describe opening an encrypted cookie, issuing a new cookie, updating
or refreshing it, deleting it from the browser, and replacing its data
key. Regeneration spans cover issuance with a new key, not revocation.
An invalid or expired cookie has the outcome `invalid_cookie`.

## Metrics

Metrics are monotonic counters (export temporality is determined by the
application's SDK/exporter) and a duration histogram:

| Metric | Type | Meaning |
| --- | --- | --- |
| `yet_another_flask_session.created` | Counter | Confirmed creation of a new record, including the replacement record during rotation. |
| `yet_another_flask_session.cleared` | Counter | Confirmed deletion of an existing record when clearing a session. |
| `yet_another_flask_session.identifiers.rotated` | Counter | Confirmed creation of a replacement record after revoking the previous identifier. |
| `yet_another_flask_session.identifiers.unrecognised` | Counter | Supplied identifiers that are malformed, unknown, expired or revoked. |
| `yet_another_flask_session.concurrent_writes.rejected` | Counter | Conditional update, refresh or regeneration rejected because the previous record is no longer active. |
| `yet_another_flask_session.backend.failures` | Counter | Session operations in which a Redis, DynamoDB or KMS call raises or is interrupted. |
| `yet_another_flask_session.operation.duration` | Histogram | Time spent in each instrumented session operation, measured in seconds. |

The KMS interface reports operation duration and backend failures only.
It does not increment server-side record creation, deletion, identifier
rotation, unrecognised identifier or rejected concurrent-write counters.

These are counts of observed operations, not a census of stored sessions.
An already absent session on clear is a successful no-op, not a confirmed
deletion. An invalidated identifier without a confirmed replacement is not
counted as a completed rotation. An uncertain first create followed by a
successful retry counts once; an orphaned record that was never confirmed
is not counted.

A rejected conditional write does not establish that another request was
responsible: expiration and SDK retry ambiguity can also cause a
rejection. A rejected read-only refresh is counted even though its response
is preserved. Failed creation conditions are reported separately through
the operation outcome, not counted as rejected concurrent writes.

The histogram uses a monotonic clock and includes successes and failures.
Where supported by the installed API, advisory histogram boundaries
distinguish sub-millisecond operations from slower network calls. Older
APIs use the SDK's default boundaries; your application can configure
histogram aggregation in its SDK.
There is no active-session gauge and instrumentation performs no extra
backend calls.

## Attributes and outcomes

Library-specific metric and attribute names use the
`yet_another_flask_session` namespace to avoid semantic convention and
third-party name clashes. Span names remain concise; their instrumentation
scope identifies the library. Spans and metrics carry the following
bounded attributes:

| Attribute | Values |
| --- | --- |
| `yet_another_flask_session.backend` | `redis`, `dynamodb`, `kms` |
| `yet_another_flask_session.operation` | `load`, `create`, `update`, `refresh`, `clear`, `regenerate` |
| `yet_another_flask_session.outcome` | `success`, `invalid_identifier`, `invalid_cookie`, `not_found`, `rejected`, `unconfirmed`, `backend_error`, `error` |

An unknown identifier or already missing record is `not_found`; a
malformed supplied identifier is `invalid_identifier`. A conditional
failure that prevents an update or rotation is `rejected`, as is a stale
read-only refresh. Exhausting the bounded creation attempts is
`unconfirmed`. An exception or interruption during a backend call is
`backend_error`; this does not establish that the backend itself caused
the interruption. Other failures inside the operation (such as a
serialisation failure or cancellation outside a storage call) are `error`.

Operations that raise, including interruptions that do not inherit from
`Exception`, are recorded as failures and re-raised unchanged, not counted
as successful creates or rotations. When a span exists, it has error
status; the same bounded category is recorded in `error.type` on spans
and metrics. Normal misses and
rejected read-only refreshes are not marked as errors. A backend failure is
not treated as an anonymous or missing session.

## Security

The library never records raw or hashed session identifiers, cookie
values, contents, individual session keys, user identifiers, credentials,
plaintext or wrapped data keys,
storage namespaces, or exception messages and stack traces. It does not
record exception events or attach exception text to span status.

This guarantee applies to telemetry emitted by this library, not other
instrumentation installed by your application. Configure Flask, Redis,
botocore and exporters to prevent recording sensitive cookies, database
command arguments, request bodies or exception details. Restrict access
to your telemetry destination as you would other operational data.

See [Security](security.md) for the session trust boundary.
