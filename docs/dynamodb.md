# Amazon DynamoDB

Install the `dynamodb` extra:

```shell
pip install 'yet-another-flask-session[dynamodb]'
```

Supply a synchronous, low-level boto3 DynamoDB client and the name of the
table in which to store sessions.

```python
import boto3
from flask import Flask
from yet_another_flask_session.dynamodb import DynamoDBSessionInterface

app = Flask(__name__)
interface = DynamoDBSessionInterface(
    client=boto3.client("dynamodb"),
    table_name="sessions",
)
app.session_interface = interface
```

The boto3 client is responsible for credentials, Region, connection
settings, timeouts and retry policy. The session interface does not create
tables, enable TTL or configure credentials.

## Table configuration

Create a table with a single String partition key, `session_key`.
Enable DynamoDB TTL using the attribute `expires_at`.
For example, to create a new development table:

```shell
aws dynamodb create-table --table-name sessions \
  --attribute-definitions AttributeName=session_key,AttributeType=S \
  --key-schema AttributeName=session_key,KeyType=HASH \
  --billing-mode PAY_PER_REQUEST

aws dynamodb wait table-exists --table-name sessions

aws dynamodb update-time-to-live --table-name sessions \
  --time-to-live-specification Enabled=true,AttributeName=expires_at
```

No sort key or secondary index is required.

| Attribute | DynamoDB type | Purpose |
| --- | --- | --- |
| `session_key` | String | Unpadded Base64url-encoded SHA-256 digest, optionally prefixed. |
| `data` | Binary | UTF-8 Tagged JSON. |
| `expires_at` | Number | Unix epoch seconds, used by TTL. |

The item size limit is DynamoDB's responsibility. Keep session data small.

There is no default prefix because a table already provides a namespace.
If applications deliberately share a table, set distinct prefixes (for
example, `key_prefix="myapp:session:"`). A prefix is not an access-control
mechanism; changing it will make existing session keys inaccessible.

## Permissions

Grant the runtime role the following actions on the specific session table:

- `dynamodb:GetItem`
- `dynamodb:PutItem`
- `dynamodb:UpdateItem`
- `dynamodb:DeleteItem`

The application's runtime role does not need table management,
`Scan` or `Query` permissions for this library.

## Expiration and consistency

DynamoDB TTL deletion is asynchronous, so the library independently
rejects expired records before physical deletion. Strongly consistent
reads avoid accepting recently revoked data in the same Region. Replacing
and refreshing an existing session requires a conditional write checking
that its expiry is still in the future.

DynamoDB expressions cannot inspect the service's current clock. Expiry
conditions compare the timestamp to the application clock sampled when
submitting the storage operation. Keep clocks synchronised, and account
for client retries and operation delays.

Use a single authoritative Region; cross-Region eventual-consistency
replication is outside the session contract. Unnecessary writes are
avoided, and read-only refresh updates the expiry without rewriting
session data.

See [Security](security.md) for application-level configuration and the
[API reference](reference/backends.md#amazon-dynamodb) for constructor details.
