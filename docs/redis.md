# Redis

Install the `redis` extra:

```shell
pip install 'yet-another-flask-session[redis]'
```

Redis 6.2 or later is supported. Supply a synchronous redis-py client. For
a production deployment using TLS:

```python
from flask import Flask
from redis import Redis
from yet_another_flask_session.redis import RedisSessionInterface

app = Flask(__name__)
interface = RedisSessionInterface(
    client=Redis.from_url("rediss://redis.example:6379"),
    key_prefix="myapp:session:",
)
app.session_interface = interface
```

Use the default bytes responses or clients configured for UTF-8 decoding.
Configure authentication, TLS, connection pools, timeouts and retry
settings on your client; the interface does not configure them.

## Key layout and expiration

Each session is stored as a Redis string. The key is the key prefix
followed by the unpadded Base64url-encoded SHA-256 digest of the identifier.
The default prefix is `session:`. The value is UTF-8 Tagged JSON.

Every stored session has a native Redis expiration. Creation and replacement
use atomic conditional writes with expiration; refresh changes only the
expiry. Redis calculates expiration from the configured lifetime using
relative expiration; the record does not depend on the application wall
clock. Permanent-cookie expiration still uses Flask's application clock.
No cleanup worker or scheduled maintenance job is required.

Redis's shared keyspace makes a different prefix useful for each application
or environment. A prefix is not a security boundary. Changing it will make
existing session keys inaccessible.

## Availability and security

Use an appropriately secured Redis service and limit client permissions to
the required keyspace and operations: `GET`, `SET`, `EXPIRE` and `DEL`.
Depending on the client configuration, authentication and connection
management may need additional permissions.

Redis can evict sessions before expiration according to its configured
eviction policy. Capacity, persistence, replication and failover durability
are store-level concerns; they are not guarantees made by this library.

See [Security](security.md) for application-level configuration and the
[API reference](reference/backends.md#redis) for constructor details.
