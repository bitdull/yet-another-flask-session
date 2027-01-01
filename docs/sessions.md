# Working with sessions

Yet Another Flask Session implements Flask's
[session interface](https://flask.palletsprojects.com/en/stable/api/#flask.sessions.SessionInterface).
It retains the usual dictionary-like behaviour, Flask's modification
tracking and its existing configuration.

This page describes the Redis and DynamoDB lifecycle. The [AWS KMS cookie
interface](kms.md) uses the same Flask dictionary API, but does not have
server-side records, revocation or conditional-write guarantees.

## Reading and writing

Use Flask's `session` object to read, write or remove values:

```python
from flask import session

session["language"] = "en-GB"
session["preferences"] = {"theme": "dark"}
session.pop("language", None)
```

Values are serialised using Flask's Tagged JSON serialiser. It supports
ordinary JSON types and the additional types recognised by Flask, including
tuples, bytes, UUIDs and datetimes. It is not pickle.

As with Flask's built-in sessions, in-place mutations to nested values aren't
automatically detected. Mark such a session as modified:

```python
session["preferences"]["theme"] = "light"
session.modified = True
```

An empty untouched session incurs no storage write or session cookie. An
existing session is read from the backend when a valid-looking cookie is
present. A missing, malformed, unknown or expired identifier opens a new,
empty session. The original identifier is never adopted when creating a
new session.

## Expiration and permanence

A browser-session cookie has no explicit expiration date. However, its
server-side record still expires to avoid retaining abandoned sessions.

Both browser-session and permanent sessions have a backend lifetime derived
from Flask's positive `PERMANENT_SESSION_LIFETIME`.

```python
from datetime import timedelta

app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(hours=8)
session.permanent = True
```

A new or modified session is stored before the response issues its cookie.
A read-only session is refreshed only if it is permanent and
`SESSION_REFRESH_EACH_REQUEST` is enabled. That refresh updates the expiry,
not the session data. Changing the configured lifetime affects subsequent
writes or refreshes; it does not retroactively shorten existing records.
Redis calculates record expiry relative to the write or refresh; DynamoDB
calculates an absolute timestamp using the application clock.

## Regeneration and logout

Flask's usual login pattern clears the session before setting the
authenticated user. Clearing and repopulating a session during one request
revokes the previous identifier and stores the new data under a fresh
identifier when Flask saves the response. No explicit regeneration is
needed in this case.

For authentication or privilege changes that do not clear the session, use
`interface.regenerate(session)`. It immediately invalidates the previously
stored identifier, keeps the session data and marks it to be saved under
a new identifier when Flask finalises the response. On a newly created
session with no persisted identifier, regeneration is a no-op.

At logout, call `session.clear()`. If the session remains empty, the
server-side record is revoked and the cookie removed when the response
is saved. If the application then adds new values (for example, a flashed
logout message), they are saved under a fresh identifier instead. If you
remove only the authentication state and retain other session values, call
`interface.regenerate(session)` to revoke the previous identifier.

See [Authentication extensions](security.md#authentication-extensions)
for integration with extensions such as Flask-Login. Neither rotation nor
revocation replaces the application's authorisation checks.

## Concurrent requests

Several requests may open a session simultaneously. If they all modify its
data, the last successful write wins; there is no field-level merge or
distributed lock. An unchanged refresh does not overwrite concurrent changes.

Conditional backend operations prevent a late write or refresh from
recreating a session that has been revoked or expired at the backend's
expiry check. A stale modification or rotation fails instead. A stale
read-only refresh preserves the original response without setting or
deleting a cookie. Backend errors still propagate.

Concurrent login or logout requests can both open the same session before
one revokes it. If the other attempts to rotate that identifier, Flask
normally returns HTTP 500 rather than creating a replacement from stale
session data. Clearing the session and leaving it empty does not require
the old record to exist and can still succeed.

An already-authorised in-flight request is not cancelled by later revocation.
Concurrent responses can arrive out of order and deliver an invalidated
cookie; that identifier cannot resolve to a live session.

See [Security](security.md) for the trust boundary and failure behaviour.
