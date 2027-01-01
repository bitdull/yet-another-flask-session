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
a failed write/rotation. Losing a concurrent race on a data change returns
an error rather than silently discarding the intended change. A failed
logout cannot promise revocation until the backend confirms it.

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

## Scope

This is an initial alpha implementation, not a claim of production
readiness. Client configuration, credentials, network controls, encryption
at rest, infrastructure and deployment remain with the application owner.
