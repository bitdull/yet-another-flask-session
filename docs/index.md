# Yet Another Flask Session

**Server-side Flask sessions backed by Redis or Amazon DynamoDB.**

Use Flask's existing `session` object and configuration. The application
supplies a storage client and assigns a session interface; session contents
are stored server-side, not in the browser's cookie.

```{warning}
Yet Another Flask Session is currently an alpha release. Its public API may
change, and it is not yet suitable for production use without independent
review and validation.
```

Start with [Installation](installation.md) and the [Quickstart](quickstart.md),
then choose the guide for your backend.

| Backend | Required extra |
| --- | --- |
| [Redis](redis.md) | `redis` |
| [Amazon DynamoDB](dynamodb.md) | `dynamodb` |

```{toctree}
:maxdepth: 2
:caption: Getting started

installation
quickstart
limitations
```

```{toctree}
:maxdepth: 2
:caption: Working with sessions

sessions
configuration
security
opentelemetry
```

```{toctree}
:maxdepth: 2
:caption: Storage backends

redis
dynamodb
```

```{toctree}
:maxdepth: 2
:caption: API reference

reference/index
```

```{toctree}
:maxdepth: 1
:caption: About the project

GitHub README <https://github.com/bitdull/yet-another-flask-session#readme>
Design rationale <https://github.com/bitdull/yet-another-flask-session/blob/main/WHY.md>
Flask documentation <https://flask.palletsprojects.com/en/stable/>
```
