# Security

The identifier, storage and revocation guarantees on this page apply to
Redis and DynamoDB. For encrypted client-side sessions, read the distinct
[AWS KMS security model](kms.md#security-and-failure-behaviour). Cookie
flags, application-level authorisation and telemetry hygiene apply to all
interfaces.

## Session identifiers and data

Each session uses a cryptographically random, opaque 256-bit bearer
identifier. The client receives the identifier in a cookie. The backend
stores its SHA-256 digest encoded as unpadded Base64url (43 characters),
optionally preceded by a key prefix. Hashing means read-only access to the
store does not directly reveal replayable session cookie values.

This does not protect a stolen browser cookie, encrypt session data, or
protect a writable, compromised session store. Session contents are
serialised as Tagged JSON and must be treated as confidential.

## Configure your application's cookies

For an HTTPS deployment, explicitly configure appropriate cookie settings
and a session lifetime. For example:

```python
from datetime import timedelta

app.config.update(
    SESSION_COOKIE_SECURE=True,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
)
```

Choose a SameSite policy that fits the application's cross-site and
authentication flows. Cookie flags do not replace an application's CSRF
protections or authorisation checks.

The library does not require Flask's `SECRET_KEY` to look up opaque session
identifiers, but other features and extensions may need it. Configure them
as normal.

## Storage security

- Restrict store access using the application's minimum necessary Redis
  permissions or DynamoDB IAM permissions.
- Use secure transport and appropriate encryption at rest.
- Isolate applications/environments through dedicated stores or key namespaces,
  with access controls appropriate to that boundary; a prefix alone is not
  an access control.
- Do not log cookies, session contents or SDK wire debug data.

## Authentication and revocation

Flask's clear-and-repopulate login pattern rotates the identifier when the
response is saved. Call `interface.regenerate(session)` at authentication
and privilege changes that do not clear the session.

At logout, either clear the entire session with `session.clear()` or
remove the authentication state and explicitly regenerate the identifier.
Removing individual authentication keys without revocation can leave the
identifier active, allowing a concurrent request to restore the old
authenticated state. Adding a flash message after clearing the session
uses a fresh identifier. For the precise behaviour, see
[Regeneration and logout](sessions.md#regeneration-and-logout).

### Authentication extensions

Modifying individual session keys alone does not automatically rotate
the identifier. For example, with
[Flask-Login](https://flask-login.readthedocs.io/), regenerate after a
successful login and after logout. In the following examples,
`interface` is the configured session interface and `user` is a user
whose credentials have already been verified:

```python
from flask import session
from flask_login import login_user, logout_user

# In the login handler:
if login_user(user):
    interface.regenerate(session)

# In the logout handler:
logout_user()
interface.regenerate(session)
```

Regeneration preserves the extension's remaining session data, including
instructions to remove a remember-me cookie. Clearing the session after
`logout_user()` can discard those instructions.

If using remember-me authentication, also regenerate when Flask-Login
restores a user from a remember-me cookie. For example, register this
handler during application setup:

```python
from flask import session
from flask_login import user_loaded_from_cookie

@user_loaded_from_cookie.connect_via(app)
def rotate_remembered_session(sender, user):
    interface.regenerate(session)
```

Regeneration revokes only the server-side session identifier, not separate
authentication tokens. Their lifetime and revocation remain the
application's responsibility.

## Telemetry

Optional [OpenTelemetry instrumentation](opentelemetry.md) records bounded
operation metadata only. It does not record identifiers (including hashed
identifiers), cookies, session data, credentials or exception details.
Review the configuration of other instrumentation and exporters
separately, since they may capture sensitive backend requests or errors.

## Failure behaviour

Backend or serialisation errors propagate to Flask, normally producing an
HTTP 500 response. They are not treated as missing sessions. The library
does not issue a new session cookie before successful storage and does not
retry session persistence when Flask finalises its error response after a
failed save. A conditional failure on creation is retried once using a
fresh identifier. An SDK retry after a lost reply can report a conditional
failure even when the original operation succeeded; an unissued record
expires naturally. An unconfirmed rotation fails closed and may require
the user to sign in again.

An unsuccessful logout cannot promise revocation until the backend
confirms it. Expired or revoked session identifiers cannot be recreated by
later updates conditional on an active record, but revocation does not
cancel actions already authorised by another in-flight request. A read-only
refresh that finds the session revoked or expired does not alter the
response status or issue a session cookie; backend exceptions propagate.

If the backend fails while opening a session, Flask may invoke a 500
error handler before a session is available. Keep 500 handlers and their
templates independent of session data, including indirect access through
flashed messages or authentication context processors. A static error
page avoids a second failure.

Backend availability, timeouts, resilience, SDK retries and application
authorisation remain the application owner's responsibility.
