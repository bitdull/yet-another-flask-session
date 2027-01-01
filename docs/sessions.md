# Working with sessions

Yet Another Flask Session implements Flask's
[session interface](https://flask.palletsprojects.com/en/stable/api/#flask.sessions.SessionInterface).
It retains the usual dictionary-like behaviour, Flask's modification
tracking and its existing configuration.

## Reading and writing

Use Flask's `session` object to read, write or remove values:

```python
from flask import session

session["user_id"] = "123"
session["preferences"] = {"theme": "dark"}
session.pop("user_id", None)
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

## Regeneration and logout

Use `interface.regenerate(session)` on successful authentication and
privilege changes. It immediately invalidates the previously stored
identifier, keeps the session data and marks it to be saved under a new
identifier when Flask finalises the response. On a newly created session
with no persisted identifier, regeneration is a no-op.

At logout, call `session.clear()` and leave the session empty. The
server-side record is revoked and the cookie removed when the response
is saved. Clearing a session and repopulating it during a single request
is not equivalent to rotating its identifier.

Neither rotation nor revocation replaces the application's authorisation
checks.

## Concurrent requests

Several requests may open a session simultaneously. If they all modify its
data, the last successful write wins; there is no field-level merge or
distributed lock. An unchanged refresh does not overwrite concurrent changes.

Conditional backend operations prevent a late write or refresh from
recreating a session that has been revoked or expired at the backend's
expiry check. A stale modification, refresh or rotation fails instead.
An already-authorised in-flight request is not cancelled by later revocation.
Concurrent responses can arrive out of order and deliver an invalidated
cookie; that identifier cannot resolve to a live session.

See [Security](security.md) for the trust boundary and failure behaviour.
