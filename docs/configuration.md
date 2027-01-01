# Configuration

Yet Another Flask Session uses Flask's existing configuration rather
than introducing additional application configuration settings. The table
below describes common Flask settings; [AWS KMS](kms.md) has separate
constructor options for data-key age and caching.

## Session and cookie settings

| Flask configuration | Behaviour |
| --- | --- |
| `SESSION_COOKIE_NAME` | Name of the session cookie. |
| `SESSION_COOKIE_DOMAIN` | Cookie domain. |
| `SESSION_COOKIE_PATH` | Cookie path. |
| `SESSION_COOKIE_SECURE` | Restrict the cookie to HTTPS. |
| `SESSION_COOKIE_HTTPONLY` | Restrict script access to the cookie. |
| `SESSION_COOKIE_SAMESITE` | Browser cross-site cookie policy. |
| `SESSION_COOKIE_PARTITIONED` | Partitioned cookie attribute. |
| `PERMANENT_SESSION_LIFETIME` | Positive session lifetime, including non-permanent browser sessions. |
| `SESSION_REFRESH_EACH_REQUEST` | Refresh a permanent session on an unchanged request. |

The library respects Flask's defaults and `Vary: Cookie` behaviour. See
[Flask configuration](https://flask.palletsprojects.com/en/stable/config/#builtin-configuration-values)
for the defaults and the meaning of the cookie attributes.

Session permanence is set with Flask's `session.permanent`. To learn how
permanence and refresh affect storage, see [Expiration and permanence](sessions.md#expiration-and-permanence).

## Server-side backend configuration

Configure the Redis or DynamoDB SDK client yourself. That includes
credentials, connection settings, TLS, timeouts and retries. The only
backend-specific settings supplied to the session interface are the client,
the optional key prefix, and, for DynamoDB, the table name.

| Backend | Default key prefix | Table |
| --- | --- | --- |
| Redis | `session:` | Not applicable |
| DynamoDB | Empty string | Required |

Use separate storage or key namespaces for different applications and
environments. Changing a prefix changes which stored session records can
be found.

See the [Redis](redis.md) and [DynamoDB](dynamodb.md) guides for the specific
backend setup.
