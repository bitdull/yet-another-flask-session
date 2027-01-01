# Why these choices?

## Native Flask integration

Assigning a SessionInterface is Flask's documented integration point.
Reusing SecureCookieSession for mapping and mutation tracking (not for
signing), TaggedJSONSerializer and Flask's cookie helpers avoids a second
extension API or an incompatible session dictionary.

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
Neither mechanism encrypts session contents. Only `regenerate(session)`
requires a new developer-facing method because Flask cannot determine when
an application authenticates a user or changes privileges.

## Expiration and concurrency

Reuse the existing Flask lifetime settings instead of introducing absolute/
idle lifetime options. Apply the lifetime to both browser and permanent
sessions so abandoned records expire. Conditional single-record writes prevent
resurrection at the backend's expiry check; last-write-wins for other
simultaneous changes matches Flask's lack of ordering guarantees. Updating
just expiration on read-only refresh avoids unnecessarily overwriting
concurrent data. Rotation invalidates first, rather than attempting a
cross-record atomic operation: if creating the new session fails, the user
may need to sign in again, but the old ID remains invalid. These checks
cannot cancel requests that have already authorised an action using a
previously valid session. Concurrent responses may arrive out of order and
deliver a now-invalid cookie.

## Failure behaviour

Backend and serialisation errors are not equivalent to absent sessions.
Propagate them, and prevent a second save on Flask's error finalisation after
a failed write/rotation. Losing a concurrent race returns an error rather
than silently discarding the intended session change. A failed logout cannot
promise revocation until the backend confirms it.

## Redis storage

Use one key with SET NX/XX EXAT, EXPIREAT and DEL. All operations are
single-key and atomic; the Redis server decides expiry at execution time.
This requires Redis 6.2 or later and avoids Lua and distributed locks. The
default `session:` prefix provides a logical namespace in the shared Redis
keyspace.

## DynamoDB storage

Use the low-level boto3 client, a single partition key and numeric TTL.
A DynamoDB table already provides a namespace, so the default key has no
prefix. An explicit prefix remains available for applications deliberately
sharing a table. Strongly consistent GetItem is necessary to avoid accepting
recently revoked data in the same Region. Conditional writes compare
expires_at to the application's current Unix second, because DynamoDB's TTL
deletion is asynchronous and expressions cannot inspect the server clock.
Expiry decisions use the application clock sampled immediately before
submitting the storage operation; synchronised clocks are required. No
indexes, scans, transactions or table creation are needed at runtime.

## Scope

This is an initial alpha implementation, not a claim of production
readiness. Client configuration, credentials, network controls, encryption
at rest, infrastructure and deployment remain with the application owner.
