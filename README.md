# Yet Another Flask Session

Server-side Flask sessions backed by Redis or Amazon DynamoDB, or encrypted
client-side sessions protected by AWS KMS, using Flask's native session interface.

**[Documentation](https://docs.bitdull.org/yet-another-flask-session/)** ·
[PyPI](https://pypi.org/project/yet-another-flask-session/) ·
[Design rationale](WHY.md)

Yet Another Flask Session requires Python 3.12 or later and Flask 3.1.3 or later.
It is independent of the Flask-Session project.

**Alpha release (`0.1.0a2`):** The library is under active development.
Its API may change, and it is not yet suitable for production use without
independent review and validation.

## Choose your backend

| Backend | Installation |
| --- | --- |
| Redis | `pip install 'yet-another-flask-session[redis]'` |
| Amazon DynamoDB | `pip install 'yet-another-flask-session[dynamodb]'` |
| AWS KMS encrypted cookies | `pip install 'yet-another-flask-session[kms]'` |

For pre-releases, add `--pre` to the pip command if necessary. Each interface has
its own optional dependencies. The documentation covers
the [quickstart](docs/quickstart.md), [configuration](docs/configuration.md),
[Redis](docs/redis.md), [DynamoDB](docs/dynamodb.md), [AWS KMS](docs/kms.md),
[security](docs/security.md), and [public API](docs/reference/index.md).

## Design

- **Native Flask integration.** Assign a session interface to
  `app.session_interface` and use Flask's `session` object and lifetime
  settings as usual.
- **Opaque identifiers (Redis and DynamoDB).** The browser holds a random bearer token. The
  session store holds only its SHA-256 digest, encoded as unpadded Base64url,
  and the Tagged JSON session contents.
- **Shared server-side session semantics.** Redis and DynamoDB implement the same lifecycle.
  Clearing and repopulating a session rotates its identifier. Conditional
  updates prevent revoked sessions from being recreated by stale writes,
  while concurrent active-session modifications use last-write-wins.
- **Encrypted cookies (AWS KMS).** Per-session data keys, authenticated
  encryption, and a bounded local key cache avoid persistent storage and a
  static session secret. Unlike server-side sessions, copied cookies cannot
  be revoked and concurrent writes cannot be conditionally rejected.
- **Optional OpenTelemetry.** Install the `opentelemetry` extra to emit
  session lifecycle spans and metrics through the application's configured
  providers. See [OpenTelemetry](docs/opentelemetry.md).
- **Explicit infrastructure.** Your application configures and supplies its
  SDK client. The library does not provision resources or configure credentials.
- **Explicit trust boundary.** Authentication, authorisation and
  infrastructure access remain application responsibilities. Encryption
  does not remove bearer-cookie replay risks.

See [WHY.md](WHY.md) for design rationale and
[Scope and limitations](docs/limitations.md) for deliberate limitations.

## Development

The project uses [uv](https://docs.astral.sh/uv/) to manage dependencies and
Python environments.

```shell
uv sync --all-extras
uv run --all-extras ruff check .
uv run --all-extras ruff format --check .
uv run --all-extras mypy
uv run --all-extras pytest
uv build
```

The same server-side acceptance tests run against Redis and DynamoDB using
fakeredis and Moto, or disposable live services. KMS encrypted cookies have
a separate contract suite using Moto and the real cryptography primitives:

```shell
TEST_REDIS_URL=redis://localhost:6379 \
TEST_DYNAMODB_ENDPOINT=http://localhost:8000 \
uv run --all-extras pytest
```

Tests create and delete temporary keys/tables, using dummy local credentials
for DynamoDB. Do not point tests at production infrastructure. CI builds
the package, tests independent backend installations and runs the shared
contract tests against the built wheel before publishing a tagged release.

## Documentation development

Documentation is maintained in Markdown in `docs/`. Sphinx, MyST and Furo
generate the website; the API reference comes from public Python objects
and docstrings.

Build the HTML:

```shell
uv run --no-dev --group docs --all-extras sphinx-build -a -W -b html docs docs/_build/html
```

Open `docs/_build/html/index.html`. For a live-reloading development server:

```shell
uv run --no-dev --group docs --all-extras --with sphinx-autobuild \
  sphinx-autobuild -a docs docs/_build/html
```

Test the executable examples (no running services or cloud credentials
required):

```shell
uv run --no-dev --group docs --all-extras sphinx-build -W -b doctest docs docs/_build/doctest
```

After renaming or removing pages, clean the generated output before building:

```shell
uv run --no-dev --group docs --all-extras sphinx-build -M clean docs docs/_build
```

The Documentation workflow builds and tests the site on the dev, docs and
main branches and on pull requests to main, and publishes to GitHub Pages on
main. Configure the repository's Pages source as GitHub Actions. The
bitdull organisation site provides the custom domain, so no project-specific
custom domain is needed.

No generated HTML should be committed. Update the documentation when
changing the public API, behaviour or supported functionality.

## Licence

[MIT](LICENSE)
