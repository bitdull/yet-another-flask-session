# Why these choices?

## Native Flask integration

Assigning a SessionInterface is Flask's documented integration point.
Reusing SecureCookieSession for mapping and mutation tracking (not for
signing), TaggedJSONSerializer and Flask's cookie helpers avoids a second
extension API or an incompatible session dictionary. Require Flask 3.1.3
or later because earlier versions miss some session accesses when setting
`Vary: Cookie` (CVE-2026-27205).

## One package, optional backends

Redis and DynamoDB were initially developed as separate repositories to keep
installation and releases independent. The implementations demonstrated that
the session lifecycle and acceptance tests were identical. Maintaining them
separately would duplicate behaviour, reviews and release automation. We
consolidated them into one library with optional dependencies, preserving
explicit backend selection and independent SDK installation. The base package
depends only on Flask; importing it does not import either backend SDK.
OpenTelemetry instrumentation is also optional.

## Opaque, hashed identifiers

A 256-bit random bearer identifier is enough for a server-side lookup; a
mandatory signature adds key management without protecting a stolen bearer
token. Hashing the ID before storage reduces the risk of direct cookie replay
from read-only store access. SHA-256 remains appropriate for high-entropy,
short-lived identifiers; no configurable hash algorithm is necessary.
Unpadded Base64url encodes the full digest in 43 printable characters rather
than hexadecimal's 64, matching the encoding of new session identifiers.
Neither mechanism encrypts session contents. Flask's documented login pattern
clears the session before populating it with authenticated data. Retaining
the old identifier in this case would permit session fixation and would
allow concurrent writes to undo a clear-and-repopulate logout. Treat an
explicit clear as revocation, rotating the identifier if the session is
repopulated. Flask cannot infer authentication or other privilege changes
that do not clear the session, so `regenerate(session)` remains available.
Removing authentication keys while retaining other data can leave the old
identifier active. Do not guess which keys represent authentication:
applications and extensions must explicitly revoke the identifier in
such cases.

## Expiration and concurrency

Reuse the existing Flask lifetime settings instead of introducing absolute/
idle lifetime options. Apply the lifetime to both browser and permanent
sessions so abandoned records expire. Conditional single-record writes prevent
resurrection at the backend's expiry check; last-write-wins for other
simultaneous changes matches Flask's lack of ordering guarantees. Updating
just expiration on read-only refresh avoids unnecessarily overwriting
concurrent data. If a refresh finds that the session is already expired or
revoked, preserve the response without issuing or deleting a cookie: no
intended data change is lost. Rotation invalidates first, rather than
attempting a cross-record atomic operation: if creating the new session
fails, the user may need to sign in again, but the old ID remains invalid.
This includes predictable failures such as invalid session data or lifetime
configuration. Validating the replacement first could leave an authenticated
session active when the application intended to revoke it at logout.
Rotation requires confirmation that the old record was active and deleted,
so a stale clear-and-repopulate or explicit regeneration cannot recreate a
revoked session under a new identifier. These checks cannot cancel requests
that have already authorised an action using a previously valid session.
Concurrent responses may arrive out of order and deliver a now-invalid
cookie.

## Failure behaviour

Backend and serialisation errors are not equivalent to absent sessions.
Propagate them, and prevent a second save on Flask's error finalisation after
a failed write/rotation, including interruptions that inherit directly from
`BaseException` and may be caught by the application. Losing a concurrent
race on a data change returns an error rather than silently discarding
the intended change. A failed logout cannot promise revocation until the
backend confirms it.

An SDK retry after a lost reply may report a conditional failure even
though the first operation succeeded. A create rejected by the condition
is retried once with a fresh random identifier; an uncertain, unissued
record expires naturally. Backend exceptions still propagate. Do not relax
the deletion condition to recover a failed rotation, as that would allow
stale requests to recreate revoked sessions.

## Redis storage

Use one key with SET NX/XX EX, EXPIRE and DEL. All operations are
single-key and atomic. Relative expiration lets Redis calculate the record
lifetime without relying on the application wall clock, rather than taking
an absolute application timestamp. This avoids Lua and distributed locks.
Flask still calculates permanent-cookie expiration using the application
clock. The default `session:` prefix provides a logical namespace in the
shared Redis keyspace.

## DynamoDB storage

Use the low-level boto3 client, a single partition key and numeric TTL.
A DynamoDB table already provides a namespace, so the default key has no
prefix. An explicit prefix remains available for applications deliberately
sharing a table. Strongly consistent GetItem is necessary to avoid accepting
recently revoked data in the same Region. Conditional writes compare
expires_at to the application's current Unix second, because DynamoDB's TTL
deletion is asynchronous and expressions cannot inspect the server clock.
Calculate the absolute expiration from the configured lifetime at the
backend operation. Expiry decisions use the application clock sampled
immediately before submitting the storage operation; synchronised clocks
are required. No indexes, scans, transactions or table creation are needed
at runtime.

## OpenTelemetry

Instrument the shared session lifecycle rather than the storage SDKs:
only the lifecycle knows the intent of a load, refresh or rotation. The
optional `opentelemetry` extra contains the API, not the SDK. The consuming
application owns provider configuration, exporting and sampling; without
the API no telemetry is emitted. This keeps the base installation small
and avoids a second configuration framework. Feature-detect advisory
histogram boundaries rather than requiring every consumer with an older
API to upgrade. If optional instrumentation cannot initialise, disable it
with a sanitised warning rather than prevent the application starting.

Flask's standard instrumentation establishes a request span after the
session has opened. Without an active trace, load metrics still provide
visibility without emitting detached root spans. The application may use
WSGI-level instrumentation to trace the complete request; the session
library does not establish its own request context.

Count confirmed operations and classify conditional failures separately
from backend errors. Interrupted operations must not be counted as
successes, including timeouts that inherit directly from BaseException. A
rotation is counted only when its replacement record has been confirmed; revocation alone is not a completed rotation.
No active-session count is maintained, because it would require extra
storage operations or bookkeeping. Library-defined metrics and attributes
use the `yet_another_flask_session` namespace to avoid collisions with
OpenTelemetry semantic conventions. All recorded attributes are bounded
categories. Suppress automatic exception recording and status descriptions
so that storage errors cannot expose session data or credentials in the
library's telemetry.

## KMS encrypted cookie sessions

Redis and DynamoDB require persistent session storage. The KMS interface
uses envelope encryption for applications that accept client-side session
semantics but do not want to distribute a long-lived shared secret. A
separate Flask SessionInterface avoids pretending that the cookie has a
server-side identifier, revocable record or conditional-write contract.
KMS generates one AES-256 data key per session; only its wrapped copy is
sent to the browser. A single envelope avoids mismatches between separate
cookies. Tagged JSON, unpadded Base64url and Flask's cookie settings remain
consistent with the rest of the library. No compression is used.

Use HKDF-SHA-256 with a random per-cookie salt to derive a message key from
the data key before AES-GCM encryption with a fresh random nonce. This
limits dependence on nonce uniqueness across independent workers using a
cached data key. Authenticate the format, timestamps, wrapped key, salt
and cookie name. Supply the configured KMS key identifier on decryption,
with a non-secret application namespace, key creation time and purpose in
the encryption context. Do not accept a client-selected KMS key or algorithm.

Cache plaintext data keys locally with a bounded capacity and non-sliding
expiry. This avoids a network call on cache hits without introducing
shared storage or sticky routing. A cold worker can recover the key from
the wrapped copy. Cache only successfully authenticated decryptions, and
allow caching to be disabled. Limit incoming and outgoing cookie size;
reject malformed envelopes before calling KMS. Invalid ciphertext is an
anonymous session, but KMS access or availability failures propagate.

Key rotation, cache retention and session validity are separate lifetimes.
Rotate after one hour by default, or on clear-and-repopulate and explicit
regeneration. A read-only rotation preserves the session expiry unless
Flask ordinarily refreshes it. Check authenticated issuance and expiry
against the accepted key age and session lifetime, limiting how long a
retired data key can authenticate a cookie. A still-valid copied cookie
can nevertheless be replayed after rotation or logout, and concurrent
responses can restore older contents. Only authoritative server-side
storage can provide the existing revocation and conditional-write
guarantees. Do not add a hidden revocation store to a stateless design.

The KMS interface uses the shared optional telemetry operation boundary,
but reports duration and backend failures rather than counting browser
cookie changes as confirmed server-side record deletions or rotations.

## Scope

This is an initial alpha implementation, not a claim of production
readiness. Client configuration, credentials, network controls, encryption
at rest, infrastructure and deployment remain with the application owner.
