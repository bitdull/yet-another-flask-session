# Security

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

Flask does not know when application authentication or privilege changes
occur. Call `interface.regenerate(session)` at those points, and leave
`session.clear()` as the final session operation at logout. For the precise
behaviour, see [Regeneration and logout](sessions.md#regeneration-and-logout).

## Failure behaviour

Backend or serialisation errors propagate to Flask, normally producing an
HTTP 500 response. They are not treated as missing sessions. The library
does not issue a new session cookie before successful storage and does not
retry session persistence when Flask finalises its error response after a
failed save.

An unsuccessful logout cannot promise revocation until the backend
confirms it. Expired or revoked session identifiers cannot be recreated by
later updates conditional on an active record, but revocation does not
cancel actions already authorised by another in-flight request.

Backend availability, timeouts, resilience, SDK retries and application
authorisation remain the application owner's responsibility.
