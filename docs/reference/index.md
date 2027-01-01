# API reference

The supported API consists of the `RedisSessionInterface`,
`DynamoDBSessionInterface` and `KMSCookieSessionInterface` classes,
imported from the respective modules under `yet_another_flask_session`.
Server-side `regenerate(session)` revokes the previous identifier; KMS
regeneration replaces the data key on the next save without revoking
previous cookie copies. Assign an instance directly to
`app.session_interface`.

The private lifecycle and session classes are implementation details.
Use Flask's public `session` API to read and modify session data.

The signatures and descriptions below are generated from the corresponding
Python objects in this version of the package.

```{toctree}
:maxdepth: 2

backends
```
