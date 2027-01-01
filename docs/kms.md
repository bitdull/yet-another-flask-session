# AWS KMS encrypted cookies

The KMS interface is an alternative to Redis and DynamoDB for applications
that do not want a persistent session store. The browser holds both the
encrypted session data and its encrypted data key. Applications use Flask's
usual session API; there is no long-lived shared session secret to distribute.

```{warning}
Unlike the server-side interfaces, this interface cannot revoke cookie
copies or prevent concurrent responses from restoring old session data.
Use Redis or DynamoDB if immediate logout/revocation and conditional
writes are requirements.
```

## Installation and configuration

```shell
pip install 'yet-another-flask-session[kms]'
```

Create a symmetric, encryption-capable AWS KMS key and configure an
application role permitted to use it. Pass a synchronous boto3 KMS client
and an explicit, non-secret namespace that identifies your application and
environment:

```python
from datetime import timedelta

import boto3
from flask import Flask, session
from yet_another_flask_session.kms import KMSCookieSessionInterface

app = Flask(__name__)
app.config.update(
    SESSION_COOKIE_SECURE=True,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
)
app.session_interface = KMSCookieSessionInterface(
    client=boto3.client("kms"),
    key_id="arn:aws:kms:eu-west-2:123456789012:key/your-key-id",
    application_name="my-application:production",
)

@app.get("/count")
def count():
    session["count"] = session.get("count", 0) + 1
    return str(session["count"])
```

Use an immutable KMS key ARN rather than an alias that might be redirected.
All workers serving the same session must use the same key, application
namespace, cookie name and lifetime configuration. Changing the key ARN
or namespace invalidates old cookies; ordinary KMS backing-key rotation
does not. The caller provides credentials, region, timeouts and retry
configuration. The library does not create or administer KMS keys.

The session mechanism does not use Flask's `SECRET_KEY`. Other Flask
extensions or features may still require it.

## Envelope encryption

1. When Flask saves a new, non-empty session, the library requests an
   AES-256 data key from KMS with `GenerateDataKey`.
2. KMS returns the plaintext data key and the same key wrapped under the
   configured KMS key. The plaintext is not sent to the browser.
3. A fresh random 256-bit salt and HKDF-SHA-256 derive an AES-256 message
   key for each cookie. AES-GCM uses a fresh random 96-bit nonce to encrypt
   Flask's Tagged JSON session data and authenticate the cookie's metadata.
4. The browser receives a single unpadded Base64url envelope containing the
   version, key creation time, cookie issuance time, session expiry, wrapped
   key, message salt, nonce and authenticated ciphertext.
5. On a subsequent request, the library retrieves the data key from its
   local cache or calls KMS `Decrypt` on a cache miss. It always verifies
   the AES-GCM tag before trusting session data.

The full metadata, wrapped key and salt are authenticated, along with
the configured cookie name. The KMS encryption context binds the wrapped
key to the application namespace, its creation time and this library's
purpose. Neither the key identifier nor a selectable encryption algorithm
is accepted from the cookie. The wire format is versioned, but is an
internal format and may change during alpha development.

The contents are encrypted, not merely signed. The browser still sees
the envelope size and timing metadata; do not place unusually large or
unnecessary sensitive data in sessions. No compression is used.

## Lifetimes and cache

| Constructor option | Default |
| --- | --- |
| `data_key_lifetime` | 1 hour |
| `cache_lifetime` | 1 hour |
| `cache_capacity` | 1,024 data keys |

Each new session has its own data key. The key is also replaced when the
application clears and repopulates a session, explicitly regenerates it,
or saves a session once the key reaches its age limit. Even a read-only
request encountering an old key issues a replacement cookie without
extending session expiry unless Flask would ordinarily refresh it.

Use Flask's `PERMANENT_SESSION_LIFETIME` to set cookie validity for both
browser and permanent sessions. Session expiry and data-key age are
independent: a cookie issued during a key's permitted encryption lifetime
may be decrypted until the cookie expires. The authenticated creation,
issuance and expiry timestamps are checked against the configured key
and session lifetimes, including when a key is already cached. Shortening
either lifetime can invalidate existing cookies. Application clocks must
be synchronised. Like Flask's default cookie sessions, a permanent-session
refresh writes the whole cookie, not only an expiry field.

The cache is a bounded, thread-safe, process-local least-recently-used
cache. Cache expiry uses a monotonic clock and does not slide on hits.
Expired entries are evicted when accessed or when a new entry is inserted;
idle process memory and Python objects do not offer guaranteed secure
zeroisation. Set `cache_capacity=0` to disable caching. An active request
may retain a key until it completes. Only successfully authenticated
cookies populate the cache on a decryption miss.

There is no persistent session database, shared key cache or need for
sticky sessions. A worker restart or cache eviction causes a KMS decrypt
on the next request; multiple simultaneous cold requests may perform
independent decrypts. Key or IAM revocation does not instantly disable
already cached keys, so choose an appropriate cache lifetime.

KMS calls are necessary for new keys and cache misses, not every read or
update. Actual latency, quotas, charges and cache hit rates depend on
session traffic, worker count, scaling and configuration.

## Security and failure behaviour

- Use a dedicated symmetric KMS key and restrict `kms:GenerateDataKey`
  and `kms:Decrypt` to the application's role and expected encryption
  context. Access to these operations, or to other operations that wrap chosen key
  material under the same encryption context, can confer the ability to
  forge sessions. Do not grant such permissions to untrusted users or
  services.
- The encryption context uses the non-secret keys `purpose` (value
  `yet-another-flask-session`), `application` and
  `data_key_created_at`. It appears in AWS CloudTrail; never include
  credentials, session contents or user identifiers in it.
- A malformed, expired, incorrectly wrapped or unauthenticated cookie
  opens an empty session. KMS access errors, unavailable services,
  throttling and interrupted operations propagate rather than silently
  treating a user as anonymous.
- Malformed envelopes are bounded and rejected before contacting KMS,
  but structurally valid attacker-controlled cookies can still cause a
  decryption request on a cache miss. Rate-limit traffic and monitor KMS
  usage; application-level rate limiting is not provided by this library.
- Cookies are bearer credentials. A copied valid cookie can be replayed
  until expiry, including after logout or key rotation. Sliding refreshes
  can extend validity; revocation, replay detection or absolute
  authentication deadlines need application state. Use server-side
  sessions when those properties are required.
- A compromised plaintext data key can expose or forge cookies associated
  with that key within its accepted validity bounds. A compromised process
  with KMS permissions has a broader blast radius. Treat process memory,
  SDK logs and cloud credentials as sensitive.
- A stale or concurrent response can replace a more recent cookie,
  including a logout response. No compare-and-set protection is possible
  without server-side state.
- The entire Set-Cookie header is limited to 4,093 bytes or Flask's smaller
  positive `MAX_COOKIE_SIZE`. The wrapped key, cryptographic metadata,
  Base64url encoding and attributes reduce the available space for
  session data. Oversized sessions fail without issuing a cookie, rather
  than being truncated or relying on browser behaviour.
- A failed save is not retried during Flask's error-response finalisation.
  A read-only request that expires during rotation or refresh retains its
  original response without issuing a cookie. Keep error pages independent
  of session data.

See AWS's [data key guidance](https://docs.aws.amazon.com/kms/latest/APIReference/API_GenerateDataKey.html),
[encryption context guidance](https://docs.aws.amazon.com/kms/latest/developerguide/encrypt_context.html)
and [data key caching thresholds](https://docs.aws.amazon.com/encryption-sdk/latest/developer-guide/thresholds.html).
The implementation uses the cryptography library's HKDF and AES-GCM
primitives; it does not use the AWS Encryption SDK's wire format.

## Regeneration and logout

Use `session.clear()` before repopulating session data at login, or
`interface.regenerate(session)` after changing privileges without clearing
the session. Both cause the next non-empty saved cookie to use a fresh data key.
Unlike server-side regeneration, this is not revocation of a previous
cookie. Clearing an empty session removes the browser cookie but cannot
delete copies already held elsewhere.

The KMS and server-side interfaces share Flask's API and Tagged JSON
serialiser, but not the server-side storage lifecycle or concurrency
contract.

Optional [OpenTelemetry](opentelemetry.md) instrumentation records KMS
cookie operation duration, outcomes and backend errors. It does not count
cookie rotations or deletions as confirmed server-side record changes.
