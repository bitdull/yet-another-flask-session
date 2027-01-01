# Installation

Yet Another Flask Session requires Python 3.12 or later and Flask 3.1.3 or
later. Install the extra for the session interface you intend to use.

| Backend | pip | uv |
| --- | --- | --- |
| Redis | `pip install 'yet-another-flask-session[redis]'` | `uv add 'yet-another-flask-session[redis]'` |
| DynamoDB | `pip install 'yet-another-flask-session[dynamodb]'` | `uv add 'yet-another-flask-session[dynamodb]'` |
| AWS KMS encrypted cookies | `pip install 'yet-another-flask-session[kms]'` | `uv add 'yet-another-flask-session[kms]'` |
| Both server-side backends | `pip install 'yet-another-flask-session[redis,dynamodb]'` | `uv add 'yet-another-flask-session[redis,dynamodb]'` |

For an alpha release, add `--pre` to the pip command if necessary, or
`--prerelease allow` to the uv command.

The core package depends only on Flask. The Redis extra installs redis-py;
the DynamoDB extra installs boto3. The KMS extra installs boto3 and
cryptography; it does not require redis-py. No backend dependencies are
installed by default. The optional `opentelemetry` extra installs the
OpenTelemetry API, not an SDK. See [OpenTelemetry](opentelemetry.md) for
setup and telemetry details.

Import the corresponding interface:

```python
from yet_another_flask_session.redis import RedisSessionInterface
```

or:

```python
from yet_another_flask_session.dynamodb import DynamoDBSessionInterface
```

For encrypted client-side cookies, see the [AWS KMS guide](kms.md):

```python
from yet_another_flask_session.kms import KMSCookieSessionInterface
```

The public package includes typing information for static type checking.

You need an existing, accessible Redis instance, DynamoDB table or KMS key. The
library does not provision infrastructure, create clients, or configure
credentials. The [Redis guide](redis.md) and [DynamoDB guide](dynamodb.md)
explain the required backend configuration.

See [Quickstart](quickstart.md) for a complete session example.
