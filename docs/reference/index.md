# API reference

The supported API consists of the `RedisSessionInterface` and
`DynamoDBSessionInterface` classes, imported from the respective modules
under `yet_another_flask_session`. Their constructors attach a backend to
Flask, and their inherited `regenerate(session)` method rotates a
session's identifier. Assign an instance directly to
`app.session_interface`.

The private lifecycle and session classes are implementation details.
Use Flask's public `session` API to read and modify session data.

The signatures and descriptions below are generated from the corresponding
Python objects in this version of the package.

```{toctree}
:maxdepth: 2

backends
```
