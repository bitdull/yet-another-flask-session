# Scope and limitations

Yet Another Flask Session is an alpha library for Flask sessions. Redis
and DynamoDB share a server-side lifecycle, while AWS KMS provides encrypted
client-side cookies. It is not a general-purpose authentication system or
storage framework.

- Python 3.12+ and Flask 3.1.3+ are supported. Only synchronous backend
  clients are supported.
- Redis 6.2+ and DynamoDB with the documented table schema are supported.
  Provisioning, credentials and SDK configuration belong to the application.
- For Redis and DynamoDB, concurrent modifications use last-write-wins, without distributed locks
  or field merging. Revocation does not cancel already-authorised in-flight
  requests.
- Flask's existing lifetime settings are used. There is no additional
  absolute session lifetime, idle timeout or configuration framework.
- There is no automatic migration from Flask's cookie sessions or other
  server-side session libraries, including Flask-Session.
- Only Flask's Tagged JSON format is used. Arbitrary serializers,
  arbitrary application-level encryption of server-side records and
  header-based session identifiers are not provided.
- AWS KMS requires a symmetric encryption key and a synchronous client.
  Its cookies are size-limited and replayable until expiry; key rotation
  does not revoke old cookie copies. See the [KMS guide](kms.md).
- User-wide revocation and session management dashboards are not provided.
- Store availability, replication, eviction, durability, capacity, security
  and application-level authorisation are external responsibilities.

See [Security](security.md) and the [design rationale](https://github.com/bitdull/yet-another-flask-session/blob/main/WHY.md)
for the security boundary and reasons for these decisions.
